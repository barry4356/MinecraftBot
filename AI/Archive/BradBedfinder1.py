"""BradBedfinder1 mission bot.

Mission (AI/BradBedfinder1.txt):
  1. Travel to 1074, 64, 11579 (corrected to 10474, 64, 11579; 1074 is a typo
     for the tunnel entrance area in this world).
  2. Take the nearby tunnel down to y=16.
  3. Claim the bed respawn point at 10477, 16, 11528.
  4. Declare success and log out.

All actions and results are appended to AI/Logs/BradBendfinder1.txt so future
runs can use the log to improve performance.
"""

import datetime
import math
import os
import sys
import threading
import time
import traceback

from javascript import require, On

mineflayer = require('mineflayer')
pathfinder = require('mineflayer-pathfinder')
Vec3 = require('vec3').Vec3

Movements = pathfinder.Movements
GoalNearXZ = pathfinder.goals.GoalNearXZ

HOST = 'localhost'
PORT = 25565
USERNAME = 'dunhambrad7@gmail.com'
AUTH = 'microsoft'

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILES_FOLDER = os.path.join(BASE_DIR, 'auth-cache')
LOG_DIR = os.path.join(BASE_DIR, 'Logs')
LOG_PATH = os.path.join(LOG_DIR, 'BradBendfinder1.txt')

# The mission text says 1074,64,11579.  In this world that is a typo for
# 10474,64,11579: the tunnel opening is immediately next to those coordinates,
# and the bed is at 10477,16,11528.
RAW_MISSION_WAYPOINT = (1074, 64, 11579)
SURFACE_WAYPOINT = (10474, 64, 11579)
SURFACE_X = 10474.5
SURFACE_Z = 11579.5

TUNNEL_ENTRY_X = 10473.5
TUNNEL_ENTRY_Z = 11579.5
TUNNEL_BOTTOM_Z = 11530.5
BED_FOOT_BLOCK = (10476, 16, 11528)
BED_HEAD_BLOCK = (10477, 16, 11528)
BED_SIDE_X = 10476.5
BED_SIDE_Z = 11529.5
BED_CLAIM_POINT = (10477, 16, 11528)

SUCCESS_CHAT = 'Success! I claimed the bed respawn point at 10477, 16, 11528.'

# A pre-planned low-gradient surface route from the spawn hill to the tunnel
# entrance.  Each consecutive pair is about 30 blocks apart, which is inside
# the server's loaded view distance (10 chunks) so mineflayer-pathfinder only
# has to plan short local paths.  The route was chosen to avoid the steep
# mountain at x~10435,z~11320 and the cliffs/water on the direct line.
ROUTE_HINTS = [
    (10387, 11010),
    (10379, 11040),
    (10394, 11068),
    (10396, 11098),
    (10397, 11128),
    (10397, 11158),
    (10411, 11188),
    (10429, 11218),
    (10444, 11248),
    (10473, 11278),
    (10491, 11301),
    (10492, 11331),
    (10481, 11356),
    (10481, 11386),
    (10468, 11416),
    (10468, 11446),
    (10470, 11476),
    (10471, 11506),
    (10472, 11536),
    (10472, 11566),
    (10474, 11579),
]

ARRIVE_RADIUS = 2.6
WAYPOINT_TIMEOUT = 38.0
WAYPOINT_RETRIES = 3
SURFACE_SPAWN_TIMEOUT = 90.0
RESPAWN_WAIT_TIMEOUT = 30.0
MAX_SESSIONS = 8
RECONNECT_DELAY = 5.0

# The server was paused in the evening (timeOfDay ~12996) at last inspection.
# The bot will still wait for night if it happens to be daytime.
NIGHT_START = 12541
NIGHT_END = 23458
MAX_BED_WAIT = 720.0


class MissionLogger:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except Exception as exc:
            print(f'Could not create log directory: {exc}', flush=True)

    def log(self, message):
        stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        line = f'[{stamp}] {message}'
        with self._lock:
            try:
                with open(self.path, 'a', encoding='utf-8') as handle:
                    handle.write(line + '\n')
            except Exception as exc:
                print(f'LOG WRITE ERROR: {exc}', flush=True)
            print(line, flush=True)

    def section(self, title):
        self.log('=' * 72)
        self.log(title)
        self.log('=' * 72)


def get_pos(entity):
    try:
        pos = entity.position
        return float(pos.x), float(pos.y), float(pos.z)
    except Exception:
        return None


def fmt_pos(pos):
    if pos is None:
        return '(unknown)'
    return f'({pos[0]:.2f}, {pos[1]:.2f}, {pos[2]:.2f})'


def dist2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def dist3d(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def js_error_message(exc):
    """Return a concise message for a bridge JavaScriptError or Python error."""
    js = getattr(exc, 'js', None)
    if js:
        first_line = str(js).strip().splitlines()[0]
        if first_line.startswith('Error:'):
            first_line = first_line[len('Error:'):].strip()
        return first_line
    return str(exc)


def get_time_info(bot):
    time_of_day = 0
    day = 0
    try:
        time_of_day = int(bot.time.timeOfDay)
    except Exception:
        pass
    try:
        day = int(bot.time.day)
    except Exception:
        pass
    try:
        raining = bool(bot.isRaining)
    except Exception:
        raining = False
    try:
        thunder = int(bot.thunderState)
    except Exception:
        thunder = 0
    storm = raining and thunder > 0
    return time_of_day, day, raining, storm


def control_states(bot, forward=False, sprint=False, jump=False, sneak=False):
    for state, value in (
        ('forward', forward),
        ('sprint', sprint),
        ('jump', jump),
        ('sneak', sneak),
    ):
        try:
            bot.setControlState(state, value)
        except Exception:
            pass


def stop_movement(bot):
    try:
        bot.clearControlStates()
    except Exception:
        pass
    control_states(bot, False, False, False, False)


def stop_pathfinder(bot):
    try:
        bot.pathfinder.setGoal(None)
    except Exception:
        pass


def cleanup_bot(bot, logger):
    stop_pathfinder(bot)
    stop_movement(bot)
    try:
        bot.quit()
    except Exception as exc:
        logger.log(f'[cleanup] bot.quit() error: {exc}')


def is_aborted(state, death_marker):
    return bool(
        state.get('disconnected')
        or state.get('mission_complete')
        or state.get('death_count', 0) != death_marker
    )


def wait_for(condition, timeout, interval=0.1, abort_check=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if abort_check is not None and abort_check():
            return False
        try:
            if condition():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def safe_block_at(bot, x, y, z):
    try:
        block = bot.blockAt(Vec3.new(int(x), int(y), int(z)))
        return block
    except Exception:
        return None


def block_description(block):
    if block is None:
        return 'None'
    try:
        name = str(block.name)
    except Exception:
        name = '?'
    pos = get_pos(block)
    return f'{name} at {fmt_pos(pos)}'


def is_bed_block(block):
    if block is None:
        return False
    try:
        return str(block.name).endswith('_bed')
    except Exception:
        return False


def log_environment(bot, logger):
    time_of_day, day, raining, storm = get_time_info(bot)
    health = None
    food = None
    spawn_point = None
    try:
        health = float(bot.health)
    except Exception:
        pass
    try:
        food = int(bot.food)
    except Exception:
        pass
    try:
        spawn_point = fmt_pos(bot.spawnPoint)
    except Exception:
        pass
    logger.log(
        f'[env] pos={fmt_pos(get_pos(bot.entity))} health={health} food={food} '
        f'timeOfDay={time_of_day} day={day} raining={raining} thunder={storm} '
        f'gameMode={bot.game.gameMode} spawnPoint={spawn_point}'
    )


def log_nearby_hostiles(bot, logger, origin=None, radius=12.0):
    if origin is None:
        origin = get_pos(bot.entity) or (10476.5, 16.0, 11528.5)
    hostiles = []
    known = {
        'zombie', 'skeleton', 'creeper', 'spider', 'cave_spider', 'drowned',
        'husk', 'stray', 'witch', 'enderman', 'slime', 'silverfish', 'phantom',
        'zombified_piglin', 'piglin_brute', 'wither_skeleton', 'blaze', 'ghast',
        'magma_cube', 'guardian', 'elder_guardian', 'shulker', 'vindicator',
        'pillager', 'ravager', 'evoker', 'vex', 'breeze', 'bogged',
    }
    try:
        entities = bot.entities
    except Exception as exc:
        logger.log(f'[hostiles] could not read bot.entities: {exc}')
        return
    try:
        keys = list(entities)
    except Exception as exc:
        logger.log(f'[hostiles] could not iterate bot.entities: {exc}')
        return
    for key in keys:
        try:
            entity = entities[key]
            if entity is None:
                continue
            try:
                if entity == bot.entity:
                    continue
            except Exception:
                pass
            name = str(getattr(entity, 'name', '?'))
            kind = str(getattr(entity, 'kind', '?'))
            pos = get_pos(entity)
            if pos is None:
                continue
            is_hostile = (kind == 'Hostile mobs') or (name in known)
            if not is_hostile:
                continue
            d = dist3d(origin, pos)
            if d <= radius:
                hostiles.append((d, name, kind, pos))
        except Exception:
            continue
    hostiles.sort(key=lambda item: item[0])
    if not hostiles:
        logger.log(f'[hostiles] none found within {radius:.0f} blocks of {fmt_pos(origin)}')
    else:
        summary = ', '.join(
            f'{name} ({kind}) {fmt_pos(pos)} d={d:.1f}'
            for d, name, kind, pos in hostiles[:20]
        )
        logger.log(f'[hostiles] {len(hostiles)} within {radius:.0f} blocks: {summary}')


def configure_pathfinder(bot, logger):
    movements = Movements(bot)
    movements.canDig = False
    movements.allow1by1towers = False
    movements.allowParkour = False
    movements.allowSprinting = True
    movements.canOpenDoors = False
    try:
        movements.maxDropDown = 4
    except Exception:
        pass
    bot.pathfinder.setMovements(movements)
    try:
        bot.pathfinder.thinkTimeout = 5000
        bot.pathfinder.tickTimeout = 40
    except Exception:
        pass
    logger.log(
        '[pathfinder] configured movements: canDig=False allow1by1towers=False '
        'allowParkour=False allowSprinting=True canOpenDoors=False maxDropDown=4'
    )
    return movements


def manual_walk_to(bot, state, logger, tx, tz, tolerance=0.35, timeout=30.0,
                   death_marker=None, allow_sprint=False, allow_jump=True,
                   label='walk'):
    """Walk directly toward an X/Z target with simple stuck detection.

    Used for the short exposed waypoint, the 1-block-wide tunnel staircase and
    the flat bedroom, where pathfinder is unnecessary and direct steering is
    both faster and more predictable.
    """
    start = time.time()
    best_distance = None
    last_progress = start
    last_jump = 0.0
    jump_until = 0.0
    start_pos = get_pos(bot.entity)
    logger.log(
        f'[walk] start {label}: from {fmt_pos(start_pos)} '
        f'to x={tx:.2f} z={tz:.2f} tol={tolerance:.2f} timeout={timeout:.0f}s'
    )
    try:
        while time.time() - start < timeout:
            if death_marker is not None and is_aborted(state, death_marker):
                logger.log(f'[walk] abort {label}: death/disconnect/complete')
                return False
            pos = get_pos(bot.entity)
            if pos is None:
                time.sleep(0.1)
                continue
            x, y, z = pos
            dx = tx - x
            dz = tz - z
            distance = math.hypot(dx, dz)
            if distance <= tolerance:
                stop_movement(bot)
                logger.log(
                    f'[walk] reached {label}: {fmt_pos(pos)} '
                    f'(dist={distance:.2f}, elapsed={time.time() - start:.1f}s)'
                )
                return True

            yaw = math.atan2(-dx, -dz)
            try:
                bot.look(yaw, 0, True)
            except Exception:
                pass
            control_states(
                bot,
                forward=True,
                sprint=bool(allow_sprint and distance > 4.0),
                jump=False,
            )
            now = time.time()
            if best_distance is None or distance < best_distance - 0.08:
                best_distance = distance
                last_progress = now
            elif allow_jump and now - last_jump > 1.6:
                try:
                    bot.setControlState('jump', True)
                    jump_until = now + 0.30
                    last_jump = now
                except Exception:
                    pass
            if jump_until and now >= jump_until:
                try:
                    bot.setControlState('jump', False)
                except Exception:
                    pass
                jump_until = 0.0
            if now - last_progress > 10.0:
                logger.log(
                    f'[walk] stuck {label} at {fmt_pos(pos)} '
                    f'(target x={tx:.2f} z={tz:.2f}, dist={distance:.2f})'
                )
                break
            time.sleep(0.08)
    finally:
        stop_movement(bot)
    end_pos = get_pos(bot.entity)
    logger.log(
        f'[walk] did not reach {label}: {fmt_pos(end_pos)} '
        f'(elapsed={time.time() - start:.1f}s)'
    )
    return False


def navigate_waypoint(bot, state, logger, wx, wz, death_marker, timeout=WAYPOINT_TIMEOUT):
    pf = bot.pathfinder

    # Ensure the destination chunk has reached the client before pathfinding.
    chunk_start = time.time()
    while time.time() - chunk_start < 12.0:
        if is_aborted(state, death_marker):
            return False
        if safe_block_at(bot, wx, 64, wz) is not None:
            break
        time.sleep(0.25)

    pos = get_pos(bot.entity)
    if pos is None:
        return False
    start_dist = dist2d(pos[0], pos[2], wx, wz)
    if start_dist <= ARRIVE_RADIUS:
        logger.log(
            f'[nav] already within {start_dist:.2f} of waypoint ({wx},{wz}) '
            f'at {fmt_pos(pos)}'
        )
        return True

    logger.log(
        f'[nav] pathfinder goal ({wx},{wz}) range=2.5 from {fmt_pos(pos)} '
        f'dist={start_dist:.1f}'
    )
    state['path_status'] = ''
    state['path_status_time'] = time.time()
    try:
        goal = GoalNearXZ(wx, wz, 2.5)
        pf.setGoal(goal)
    except Exception as exc:
        logger.log(f'[nav] setGoal error: {exc}')
        return False

    start = time.time()
    best = start_dist
    last_progress = start
    last_log = 0.0
    nudge_count = 0
    try:
        while time.time() - start < timeout:
            if is_aborted(state, death_marker):
                logger.log('[nav] aborting: death/disconnect/complete')
                return False
            pos = get_pos(bot.entity)
            if pos is None:
                time.sleep(0.1)
                continue
            x, y, z = pos
            d = dist2d(x, z, wx, wz)
            now = time.time()
            if d <= 2.8:
                logger.log(
                    f'[nav] reached waypoint ({wx},{wz}) at {fmt_pos(pos)} '
                    f'(dist={d:.2f}, elapsed={now - start:.1f}s)'
                )
                return True
            if d < best - 0.35:
                best = d
                last_progress = now
            if now - last_log >= 3.0:
                health = None
                try:
                    health = float(bot.health)
                except Exception:
                    pass
                logger.log(
                    f'[nav] progress pos={fmt_pos(pos)} target=({wx},{wz}) '
                    f'dist={d:.1f} pf_status={state.get("path_status", "")!r} '
                    f'health={health} elapsed={now - start:.1f}s'
                )
                last_log = now
            status = state.get('path_status', '')
            status_time = state.get('path_status_time', 0.0)
            if status == 'noPath' and now - status_time > 1.0:
                logger.log(f'[nav] pathfinder status=noPath at {fmt_pos(pos)} dist={d:.1f}')
                break
            if status == 'timeout' and now - status_time > 2.0:
                logger.log(f'[nav] pathfinder status=timeout at {fmt_pos(pos)} dist={d:.1f}')
                break
            if now - last_progress > 6.0:
                nudge_count += 1
                logger.log(
                    f'[nav] no progress for 6s at {fmt_pos(pos)} dist={d:.1f}; '
                    f'nudging toward waypoint (nudge #{nudge_count})'
                )
                stop_pathfinder(bot)
                time.sleep(0.1)
                try:
                    dx = wx - x
                    dz = wz - z
                    yaw = math.atan2(-dx, -dz)
                    bot.look(yaw, 0, True)
                    control_states(bot, forward=True, sprint=False, jump=True)
                    time.sleep(0.55)
                    control_states(bot, forward=True, sprint=False, jump=False)
                    time.sleep(0.35)
                except Exception:
                    pass
                finally:
                    stop_movement(bot)
                last_progress = time.time()
                best = d
                if nudge_count >= 3:
                    logger.log('[nav] nudges did not help; abandoning waypoint attempt')
                    break
                state['path_status'] = ''
                state['path_status_time'] = time.time()
                try:
                    pf.setGoal(goal)
                except Exception as exc:
                    logger.log(f'[nav] re-setGoal error: {exc}')
                    break
            time.sleep(0.15)
    finally:
        stop_pathfinder(bot)
    end_pos = get_pos(bot.entity)
    logger.log(
        f'[nav] waypoint ({wx},{wz}) not reached in {time.time() - start:.1f}s: '
        f'ended at {fmt_pos(end_pos)}, last pf_status={state.get("path_status", "")!r}'
    )
    return False


def travel_to_surface_waypoint(bot, state, logger, death_marker):
    logger.log(
        f'[stage 1] Travel to surface waypoint {SURFACE_WAYPOINT} '
        f'(mission text raw waypoint {RAW_MISSION_WAYPOINT} treated as typo)'
    )
    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[stage 1] no player position available')
        return False
    start_x, start_z = pos[0], pos[2]
    route = list(ROUTE_HINTS)

    # Join the planned route at the nearest hint.  This handles both the saved
    # player position near 10391,10980 and the world spawn near 10406,11014.
    start_index = min(
        range(len(route)),
        key=lambda i: dist2d(start_x, start_z, route[i][0], route[i][1]),
    )
    logger.log(
        f'[stage 1] current pos={fmt_pos(pos)}; joining route at hint '
        f'{start_index + 1}/{len(route)} {route[start_index]}'
    )

    for index in range(start_index, len(route)):
        if is_aborted(state, death_marker):
            return False
        hx, hz = route[index]
        pos = get_pos(bot.entity)
        if pos is None:
            time.sleep(0.2)
            continue
        current_distance = dist2d(pos[0], pos[2], hx, hz)
        if current_distance <= ARRIVE_RADIUS:
            logger.log(
                f'[stage 1] hint {index + 1}/{len(route)} ({hx},{hz}) '
                f'already within {current_distance:.2f} at {fmt_pos(pos)}'
            )
            continue

        reached = False
        for attempt in range(1, WAYPOINT_RETRIES + 1):
            if is_aborted(state, death_marker):
                return False
            logger.log(
                f'[stage 1] hint {index + 1}/{len(route)} ({hx},{hz}) '
                f'attempt {attempt}/{WAYPOINT_RETRIES} dist={current_distance:.1f}'
            )
            if navigate_waypoint(
                bot, state, logger, hx, hz, death_marker,
                timeout=WAYPOINT_TIMEOUT if attempt == 1 else 22.0,
            ):
                reached = True
                break
            if is_aborted(state, death_marker):
                return False
            # Direct steering fallback for a short burst; it can hop over a
            # single fence/tree/terrain lip that made local pathfinding fail.
            logger.log(f'[stage 1] fallback direct walk toward hint ({hx},{hz})')
            manual_walk_to(
                bot, state, logger, hx, hz, tolerance=3.0, timeout=6.0,
                death_marker=death_marker, allow_sprint=True, allow_jump=True,
                label=f'hint {index + 1} fallback',
            )
            pos = get_pos(bot.entity)
            if pos is not None:
                current_distance = dist2d(pos[0], pos[2], hx, hz)
                if current_distance <= ARRIVE_RADIUS + 0.5:
                    reached = True
                    break

        if not reached:
            logger.log(
                f'[stage 1] WARNING: could not reach hint {index + 1} ({hx},{hz}); '
                'skipping to next hint'
            )

    # Settle exactly at the surface waypoint block.  The tunnel entrance is
    # directly one block west of 10474.5, 11579.5.
    if is_aborted(state, death_marker):
        return False
    pos = get_pos(bot.entity)
    logger.log(f'[stage 1] route finished at {fmt_pos(pos)}; centering on waypoint')
    if not manual_walk_to(
        bot, state, logger, SURFACE_X, SURFACE_Z, tolerance=0.30, timeout=15.0,
        death_marker=death_marker, allow_sprint=False, allow_jump=True,
        label='surface waypoint center',
    ):
        pos = get_pos(bot.entity)
        if pos is None or dist2d(pos[0], pos[2], SURFACE_X, SURFACE_Z) > 1.5:
            logger.log('[stage 1] FAILED to center on surface waypoint')
            return False
    pos = get_pos(bot.entity)
    if pos is None:
        return False
    surface_dist = dist2d(pos[0], pos[2], SURFACE_X, SURFACE_Z)
    logger.log(
        f'[stage 1] RESULT: at surface waypoint {fmt_pos(pos)} '
        f'horizontal_error={surface_dist:.2f} vertical_error={pos[1] - 64.0:.2f}'
    )
    return surface_dist <= 1.5


def enter_and_descend_tunnel(bot, state, logger, death_marker):
    logger.log('[stage 2] Entering nearby tunnel and descending to y=16')
    pos = get_pos(bot.entity)
    logger.log(f'[stage 2] starting descent from {fmt_pos(pos)}')

    # If a previous session/respawn left the bot already down inside the
    # opening or staircase, skip the surface entry step.
    already_inside = (
        pos is not None
        and pos[1] <= 62.0
        and abs(pos[0] - TUNNEL_ENTRY_X) <= 0.9
        and 11528.0 <= pos[2] <= TUNNEL_ENTRY_Z + 0.5
    )
    if already_inside:
        logger.log(f'[stage 2] already inside tunnel at {fmt_pos(pos)}; skipping entry drop')
    else:
        # Step west from the surface waypoint block into the 1-wide shaft opening
        # at (10473, *, 11579).  Stop just past the edge so gravity drops us in.
        if not manual_walk_to(
            bot, state, logger, TUNNEL_ENTRY_X, TUNNEL_ENTRY_Z, tolerance=0.18,
            timeout=8.0, death_marker=death_marker, allow_sprint=False,
            allow_jump=False, label='tunnel entry step west',
        ):
            # If we are already at least partly into the opening, gravity may have
            # dropped us before the tolerance check; that is fine.
            pos = get_pos(bot.entity)
            if pos is None or pos[1] > 62.5:
                logger.log('[stage 2] could not step into tunnel opening; trying nudge west')
                try:
                    stop_pathfinder(bot)
                    bot.look(math.pi / 2.0, 0, True)
                    control_states(bot, forward=True, sprint=False, jump=False)
                    time.sleep(0.45)
                finally:
                    stop_movement(bot)
            else:
                logger.log(f'[stage 2] entered opening during walk: {fmt_pos(get_pos(bot.entity))}')

        # Let the 3-block drop settle.
        settle_deadline = time.time() + 2.5
        while time.time() < settle_deadline:
            if is_aborted(state, death_marker):
                return False
            pos = get_pos(bot.entity)
            if pos is not None and pos[1] <= 61.8:
                break
            time.sleep(0.1)
        pos = get_pos(bot.entity)
        logger.log(f'[stage 2] after drop into opening: {fmt_pos(pos)}')
        if pos is None or pos[1] > 62.5:
            logger.log('[stage 2] FAILED: still above tunnel opening (expected y~61)')
            return False

    # Walk straight north (-z) down the staircase at x=10473.5.  Each step
    # drops one block, continuing until the room at y=16 is reached.
    for attempt in range(1, 3):
        if is_aborted(state, death_marker):
            return False
        logger.log(f'[stage 2] staircase descent attempt {attempt}/2')
        reached = manual_walk_to(
            bot, state, logger, TUNNEL_ENTRY_X, TUNNEL_BOTTOM_Z, tolerance=0.55,
            timeout=45.0, death_marker=death_marker, allow_sprint=False,
            allow_jump=False, label='tunnel staircase descent',
        )
        pos = get_pos(bot.entity)
        logger.log(f'[stage 2] staircase attempt {attempt} end pos={fmt_pos(pos)}')
        if pos is not None and pos[1] <= 17.5 and pos[2] <= 11532.5:
            reached = True
        if reached:
            break
        if pos is not None and pos[1] <= 17.5:
            # We are at the right depth; finish walking into the room.
            break
        if pos is not None:
            logger.log(
                f'[stage 2] descent incomplete at y={pos[1]:.2f} z={pos[2]:.2f}; '
                'continuing toward x=10473.5, z=11530.5'
            )

    pos = get_pos(bot.entity)
    if pos is None:
        return False
    ok = (15.0 <= pos[1] <= 17.6) and dist2d(pos[0], pos[2], TUNNEL_ENTRY_X, TUNNEL_BOTTOM_Z) <= 3.5
    logger.log(
        f'[stage 2] RESULT: bottom position {fmt_pos(pos)} y={pos[1]:.2f} '
        f'(expected around y=16) ok={ok}'
    )
    return ok


def find_bed_candidates(bot, logger):
    candidates = []
    seen = set()
    for label, (bx, by, bz) in (
        ('foot', BED_FOOT_BLOCK),
        ('head', BED_HEAD_BLOCK),
    ):
        block = safe_block_at(bot, bx, by, bz)
        logger.log(f'[bed] expected {label} block ({bx},{by},{bz}): {block_description(block)}')
        if is_bed_block(block):
            key = (bx, by, bz)
            if key not in seen:
                seen.add(key)
                candidates.append((label, block))

    if candidates:
        return candidates

    logger.log('[bed] expected bed blocks not found; scanning room area for any bed')
    for x in range(10470, 10483):
        for z in range(11522, 11535):
            for y in (16, 17, 15, 18):
                block = safe_block_at(bot, x, y, z)
                if is_bed_block(block):
                    key = (x, y, z)
                    if key not in seen:
                        seen.add(key)
                        candidates.append((f'scan({x},{y},{z})', block))
    if candidates:
        logger.log(f'[bed] scan found {len(candidates)} bed block(s)')
    else:
        logger.log('[bed] scan found no bed blocks in room area')
    return candidates


def attempt_sleep(bot, state, logger, death_marker):
    pos = get_pos(bot.entity)
    if pos is None:
        return False, 'no player position'
    bedside_dist = dist2d(pos[0], pos[2], BED_SIDE_X, BED_SIDE_Z)
    if bedside_dist > 0.9 or abs(pos[1] - 16.0) > 1.5:
        logger.log(
            f'[bed] repositioning beside bed from {fmt_pos(pos)} to '
            f'({BED_SIDE_X:.2f}, 16, {BED_SIDE_Z:.2f})'
        )
        manual_walk_to(
            bot, state, logger, BED_SIDE_X, BED_SIDE_Z, tolerance=0.30,
            timeout=10.0, death_marker=death_marker, allow_sprint=False,
            allow_jump=False, label='beside bed',
        )
    candidates = find_bed_candidates(bot, logger)
    if not candidates:
        return False, 'no bed block found'
    last_error = ''
    for label, block in candidates:
        if is_aborted(state, death_marker):
            return False, 'aborted'
        try:
            bpos = get_pos(block)
            logger.log(f'[bed] attempting bot.sleep on {label} {block_description(block)}')
            try:
                bot.lookAt(block.position.offset(0.5, 0.6, 0.5), True)
            except Exception:
                pass
            bot.sleep(block)
            logger.log(
                f'[bed] bot.sleep returned successfully; isSleeping={bool(bot.isSleeping)} '
                f'bed={block_description(block)} at {fmt_pos(bpos)}'
            )
            return True, ''
        except Exception as exc:
            last_error = js_error_message(exc)
            logger.log(f'[bed] bot.sleep failed on {label}: {last_error}')
            low = last_error.lower()
            if 'not a bed' in low or 'half bed' in low or 'cant click' in low:
                continue
            return False, last_error
    return False, last_error or 'all bed attempts failed'


def claim_bed_respawn(bot, state, logger, death_marker):
    logger.log(
        f'[stage 3] Claim bed respawn point at {BED_CLAIM_POINT} '
        f'(bed blocks {BED_FOOT_BLOCK} / {BED_HEAD_BLOCK})'
    )
    # Walk from the tunnel bottom into the room, then beside the bed foot.
    room_x, room_z = 10476.5, 11530.5
    pos = get_pos(bot.entity)
    if pos is None:
        return False
    if abs(pos[1] - 16.0) <= 1.5:
        if dist2d(pos[0], pos[2], room_x, room_z) > 0.7:
            if not manual_walk_to(
                bot, state, logger, room_x, room_z, tolerance=0.35, timeout=12.0,
                death_marker=death_marker, allow_sprint=False, allow_jump=False,
                label='room center walk',
            ):
                pos = get_pos(bot.entity)
                if pos is None or dist2d(pos[0], pos[2], room_x, room_z) > 1.0:
                    logger.log('[stage 3] could not walk to room center; continuing anyway')
        pos = get_pos(bot.entity)
        if pos is not None and dist2d(pos[0], pos[2], BED_SIDE_X, BED_SIDE_Z) > 0.45:
            manual_walk_to(
                bot, state, logger, BED_SIDE_X, BED_SIDE_Z, tolerance=0.30,
                timeout=8.0, death_marker=death_marker, allow_sprint=False,
                allow_jump=False, label='bed foot side',
            )
    pos = get_pos(bot.entity)
    logger.log(f'[stage 3] at bed side position {fmt_pos(pos)}')
    # Verify both bed blocks exist and log them even before night check.
    find_bed_candidates(bot, logger)

    start = time.time()
    last_wait_log = 0.0
    last_retry_log = 0.0
    last_hostile_log = 0.0
    attempt_count = 0
    last_error_logged = None
    while time.time() - start < MAX_BED_WAIT:
        if is_aborted(state, death_marker):
            logger.log('[stage 3] aborted while waiting to claim bed')
            return False
        time_of_day, day, raining, storm = get_time_info(bot)
        night = storm or (NIGHT_START <= time_of_day <= NIGHT_END)
        now = time.time()
        if not night:
            if now - last_wait_log >= 10.0:
                logger.log(
                    f'[stage 3] waiting for night/thunderstorm: timeOfDay={time_of_day} '
                    f'day={day} raining={raining} storm={storm} '
                    f'elapsed_wait={now - start:.1f}s'
                )
                last_wait_log = now
            time.sleep(0.5)
            continue

        attempt_count += 1
        if now - last_retry_log >= 2.5:
            logger.log(
                f'[stage 3] night/storm active (timeOfDay={time_of_day}, storm={storm}); '
                f'sleep attempt #{attempt_count} at {fmt_pos(get_pos(bot.entity))}'
            )
            last_retry_log = now
        ok, error = attempt_sleep(bot, state, logger, death_marker)
        if ok:
            sleep_start = time.time()
            logger.log('[stage 3] sleep accepted; waiting briefly for sleep state/time skip')
            while time.time() - sleep_start < 6.5:
                if is_aborted(state, death_marker):
                    break
                try:
                    if not bot.isSleeping:
                        break
                except Exception:
                    break
                time.sleep(0.25)
            try:
                still_sleeping = bool(bot.isSleeping)
            except Exception:
                still_sleeping = False
            if still_sleeping:
                logger.log('[stage 3] still sleeping after wait; waking before success chat')
                try:
                    bot.wake()
                except Exception as exc:
                    logger.log(f'[stage 3] wake error: {exc}')
                time.sleep(0.5)
            t_after, day_after, raining_after, storm_after = get_time_info(bot)
            world_spawn = None
            try:
                world_spawn = fmt_pos(bot.spawnPoint)
            except Exception:
                pass
            logger.log(
                f'[stage 3] RESULT: sleep successful (bed respawn claimed); '
                f'isSleeping={bool(bot.isSleeping)} worldSpawnPoint={world_spawn} '
                f'timeOfDay_after={t_after} day_after={day_after} '
                f'raining={raining_after} storm={storm_after}'
            )
            return True
        low = error.lower()
        if low != last_error_logged or now - last_retry_log >= 15.0:
            logger.log(f'[stage 3] sleep attempt #{attempt_count} failed: {error}')
            last_error_logged = low
        if 'monsters' in low:
            if now - last_hostile_log >= 10.0:
                log_nearby_hostiles(bot, logger)
                last_hostile_log = now
            time.sleep(3.0)
        elif 'too far' in low:
            manual_walk_to(
                bot, state, logger, BED_SIDE_X, BED_SIDE_Z, tolerance=0.25,
                timeout=8.0, death_marker=death_marker, allow_sprint=False,
                allow_jump=False, label='bed foot side retry',
            )
            time.sleep(1.0)
        else:
            time.sleep(2.0)

    logger.log(
        f'[stage 3] FAILED: timed out after {time.time() - start:.1f}s waiting to claim bed'
    )
    log_nearby_hostiles(bot, logger)
    return False


def run_mission(bot, state, logger, death_marker, session_attempt):
    logger.section(
        f'MISSION START (session {session_attempt}, death_count={death_marker})'
    )

    # Give physics/chunks a moment to settle after spawn/respawn.
    time.sleep(1.0)
    if is_aborted(state, death_marker):
        return False
    log_environment(bot, logger)

    # Resume support: a reconnect or an earlier death can leave the bot at the
    # bed room or inside the tunnel, in which case earlier stages are skipped.
    pos = get_pos(bot.entity)
    in_lower_room = (
        pos is not None
        and 15.0 <= pos[1] <= 20.0
        and 10468.0 <= pos[0] <= 10485.0
        and 11520.0 <= pos[2] <= 11535.0
    )
    if in_lower_room:
        logger.log(
            f'[mission] already in lower room at {fmt_pos(pos)}; '
            'skipping stage 1 surface travel and stage 2 tunnel descent'
        )
    else:
        if not travel_to_surface_waypoint(bot, state, logger, death_marker):
            logger.log('[mission] FAILED in stage 1 (travel to surface waypoint)')
            return False
        if is_aborted(state, death_marker):
            return False

        if not enter_and_descend_tunnel(bot, state, logger, death_marker):
            logger.log('[mission] FAILED in stage 2 (tunnel descent to y=16)')
            return False
        if is_aborted(state, death_marker):
            return False

    if not claim_bed_respawn(bot, state, logger, death_marker):
        logger.log('[mission] FAILED in stage 3 (claim bed respawn point)')
        return False
    if is_aborted(state, death_marker):
        return False

    logger.section('[stage 4] DECLARE SUCCESS')
    pos = get_pos(bot.entity)
    logger.log(
        f'[success] claimed bed respawn point at {BED_CLAIM_POINT}; '
        f'bot position={fmt_pos(pos)}'
    )
    try:
        bot.chat(SUCCESS_CHAT)
        logger.log(f'[success] chat sent: {SUCCESS_CHAT}')
    except Exception as exc:
        logger.log(f'[success] chat error: {exc}')
    time.sleep(1.5)
    logger.log(
        '[result] SUCCESS: travel -> tunnel y=16 -> bed respawn claim complete; '
        'logging out now'
    )
    state['mission_complete'] = True
    return True


def run_bot(session_attempt, logger):
    logger.section(
        f'Session {session_attempt}/{MAX_SESSIONS} connecting to '
        f'{HOST}:{PORT} as {USERNAME}'
    )
    logger.log(
        f'[startup] python={sys.version.split()[0]} base_dir={BASE_DIR} '
        f'log={LOG_PATH} profiles={PROFILES_FOLDER}'
    )
    logger.log(
        f'[mission] raw_waypoint={RAW_MISSION_WAYPOINT} '
        f'corrected_waypoint={SURFACE_WAYPOINT} tunnel=({TUNNEL_ENTRY_X},y16,{TUNNEL_BOTTOM_Z}) '
        f'bed={BED_CLAIM_POINT} bed_blocks=({BED_FOOT_BLOCK},{BED_HEAD_BLOCK})'
    )

    bot = None
    state = {
        'disconnected': False,
        'mission_complete': False,
        'dead': False,
        'death_count': 0,
        'spawn_count': 0,
        'path_status': '',
        'path_status_time': 0.0,
        'last_health': None,
        'kicked': False,
    }
    spawned_event = threading.Event()
    disconnected_event = threading.Event()

    def safe_log(message):
        try:
            logger.log(message)
        except Exception:
            pass

    try:
        bot = mineflayer.createBot({
            'host': HOST,
            'port': PORT,
            'username': USERNAME,
            'auth': AUTH,
            'profilesFolder': PROFILES_FOLDER,
            'respawn': True,
        })
        try:
            bot.loadPlugin(pathfinder.pathfinder)
        except Exception as exc:
            logger.log(f'[startup] loadPlugin(pathfinder) error: {exc}')

        @On(bot, 'login')
        def on_login(*args):
            safe_log(f'[event] login: {args[:1]}')

        @On(bot, 'spawn')
        def on_spawn(*args):
            state['spawn_count'] += 1
            state['dead'] = False
            spawned_event.set()
            pos = get_pos(bot.entity)
            try:
                health = float(bot.health)
            except Exception:
                health = None
            try:
                food = int(bot.food)
            except Exception:
                food = None
            try:
                sp = fmt_pos(bot.spawnPoint)
            except Exception:
                sp = '?'
            t, day, raining, storm = get_time_info(bot)
            safe_log(
                f'[event] spawn #{state["spawn_count"]}: pos={fmt_pos(pos)} '
                f'health={health} food={food} timeOfDay={t} day={day} '
                f'raining={raining} storm={storm} spawnPoint={sp}'
            )
            if state['spawn_count'] == 1:
                try:
                    bot.chat('BradBedfinder1 starting mission')
                except Exception:
                    pass

        @On(bot, 'death')
        def on_death(*args):
            state['dead'] = True
            state['death_count'] += 1
            pos = get_pos(bot.entity)
            try:
                health = float(bot.health)
            except Exception:
                health = None
            safe_log(
                f'[event] death #{state["death_count"]} at {fmt_pos(pos)} '
                f'health={health}; auto-respawn enabled (options.respawn=True)'
            )

        @On(bot, 'respawn')
        def on_respawn(*args):
            state['dead'] = False
            safe_log('[event] respawn packet received')

        @On(bot, 'health')
        def on_health(*args):
            try:
                health = float(bot.health)
                food = int(bot.food)
            except Exception:
                return
            previous = state.get('last_health')
            state['last_health'] = health
            if previous is None or abs(health - previous) >= 0.5 or health <= 0.0:
                safe_log(f'[event] health={health:.1f} food={food}')

        @On(bot, 'messagestr')
        def on_messagestr(*args):
            try:
                message = str(args[0]) if args else ''
                if len(message) > 400:
                    message = message[:400] + '...'
                safe_log(f'[chat] {message}')
            except Exception:
                pass

        @On(bot, 'path_update')
        def on_path_update(*args):
            try:
                results = args[0]
                status = str(results.status)
                state['path_status'] = status
                state['path_status_time'] = time.time()
                if status not in ('success', 'partial'):
                    safe_log(f'[pathfinder] path_update status={status}')
            except Exception as exc:
                safe_log(f'[pathfinder] path_update handler error: {exc}')

        @On(bot, 'goal_reached')
        def on_goal_reached(*args):
            try:
                safe_log('[pathfinder] goal_reached')
            except Exception:
                pass

        @On(bot, 'kicked')
        def on_kicked(*args):
            state['kicked'] = True
            reason = ''
            try:
                reason = ' '.join(str(a) for a in args)
            except Exception:
                pass
            if len(reason) > 800:
                reason = reason[:800] + '...'
            safe_log(f'[event] kicked: {reason}')

        @On(bot, 'error')
        def on_error(*args):
            try:
                err = str(args[0]) if args else ''
                if len(err) > 800:
                    err = err[:800] + '...'
                safe_log(f'[event] error: {err}')
            except Exception:
                pass

        @On(bot, 'end')
        def on_end(*args):
            state['disconnected'] = True
            disconnected_event.set()
            safe_log(f'[event] end: {args[:1]}')

        # Wait for the initial spawn.
        logger.log(f'[startup] waiting up to {SURFACE_SPAWN_TIMEOUT:.0f}s for spawn...')
        if not wait_for(
            lambda: spawned_event.is_set() or state['disconnected'],
            SURFACE_SPAWN_TIMEOUT,
            interval=0.25,
        ):
            logger.log('[startup] FAILED: timed out waiting for spawn')
            cleanup_bot(bot, logger)
            return 'spawn_timeout'
        if state['disconnected'] or not spawned_event.is_set():
            logger.log('[startup] FAILED: disconnected before spawn')
            return 'disconnected_before_spawn'

        # Configure pathfinder after spawn so the registry/chunks are ready.
        try:
            configure_pathfinder(bot, logger)
        except Exception as exc:
            logger.log(f'[startup] configure_pathfinder error: {exc}')
            logger.log(traceback.format_exc())
            cleanup_bot(bot, logger)
            return 'pathfinder_setup_error'

        # Give loaded chunks a short moment, then run the mission.
        time.sleep(1.5)
        mission_round = 0
        while not state['disconnected'] and not state['mission_complete']:
            mission_round += 1
            if mission_round > 10:
                logger.log('[mission] too many death/respawn rounds in one session')
                break
            deaths_before = state['death_count']
            spawns_before = state['spawn_count']
            try:
                success = run_mission(
                    bot, state, logger, deaths_before, session_attempt
                )
            except Exception as exc:
                logger.log(f'[mission] exception: {exc}')
                logger.log(traceback.format_exc())
                success = False
            if success:
                break
            if state['disconnected']:
                break
            if state['death_count'] > deaths_before:
                logger.log(
                    f'[mission] died during round {mission_round}; waiting up to '
                    f'{RESPAWN_WAIT_TIMEOUT:.0f}s for respawn'
                )
                respawned = wait_for(
                    lambda: state['spawn_count'] > spawns_before and not state['dead'],
                    RESPAWN_WAIT_TIMEOUT,
                    interval=0.25,
                    abort_check=lambda: state['disconnected'],
                )
                if not respawned:
                    logger.log('[mission] FAILED: did not respawn after death')
                    break
                logger.log(
                    f'[mission] respawned at {fmt_pos(get_pos(bot.entity))}; '
                    f'retrying mission from current position'
                )
                time.sleep(1.0)
                try:
                    configure_pathfinder(bot, logger)
                except Exception as exc:
                    logger.log(f'[mission] re-configure_pathfinder error: {exc}')
                continue
            logger.log('[mission] round failed without a death; ending session to reconnect')
            break

        if state['mission_complete']:
            logger.log('[session] mission complete; logging out cleanly')
            cleanup_bot(bot, logger)
            # Wait briefly for the disconnect event so logout is observed.
            disconnected_event.wait(timeout=3.0)
            logger.log(f'[session] logged out; disconnected={state["disconnected"]}')
            return 'success'

        cleanup_bot(bot, logger)
        disconnected_event.wait(timeout=2.0)
        return 'mission_failed'
    except Exception as exc:
        logger.log(f'[session] unhandled exception: {exc}')
        logger.log(traceback.format_exc())
        if bot is not None:
            cleanup_bot(bot, logger)
        return 'exception'


def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    logger = MissionLogger(LOG_PATH)
    logger.section(
        f'BradBedfinder1 run start {datetime.datetime.now().isoformat(timespec="seconds")}'
    )
    logger.log(
        'Mission steps: (1) travel 10474,64,11579 [raw 1074,64,11579] '
        '(2) tunnel down to y=16 (3) claim bed respawn at 10477,16,11528 '
        '(4) declare success and log out'
    )
    final_result = 'not_started'
    try:
        for attempt in range(1, MAX_SESSIONS + 1):
            try:
                result = run_bot(attempt, logger)
            except Exception as exc:
                logger.log(f'[main] run_bot exception: {exc}')
                logger.log(traceback.format_exc())
                result = 'exception'
            logger.log(f'[main] session {attempt} result: {result}')
            if result == 'success':
                final_result = 'success'
                break
            final_result = result
            if attempt < MAX_SESSIONS:
                logger.log(
                    f'[main] reconnecting in {RECONNECT_DELAY:.0f}s '
                    f'(attempt {attempt}/{MAX_SESSIONS})'
                )
                time.sleep(RECONNECT_DELAY)
        logger.section(
            f'BradBedfinder1 run finished: result={final_result} '
            f'at {datetime.datetime.now().isoformat(timespec="seconds")}'
        )
    finally:
        logger.log(f'[main] exiting with result={final_result}')
    return 0 if final_result == 'success' else 1


def shutdown_bridge():
    """Stop the Node bridge and flush logs without hanging on atexit.

    The jspybridge atexit hook waits for active @On callbacks while the Node
    process is still alive, which would otherwise prevent the script from
    exiting after a successful logout.
    """
    try:
        import javascript
        javascript.terminate()
    except Exception:
        pass
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass


if __name__ == '__main__':
    exit_code = 1
    try:
        exit_code = main()
    except BaseException:
        traceback.print_exc()
        exit_code = 1
    finally:
        shutdown_bridge()
        os._exit(exit_code)
