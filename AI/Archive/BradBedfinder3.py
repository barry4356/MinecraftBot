"""BradBedfinder3 mission bot.

Mission (AI/BradBedfinder3.txt):
  1. Keep detailed logs of every action and result in
     AI/Logs/BradBendfinder1.txt (append, never overwrite).
  2. Walk up the nearby staircase from the underground spawn to the overworld.
  3. Travel to coordinates 10427, 63, 11608.
  4. Find the nearest bed dynamically and claim it as the respawn point.
  5. Declare success and log out cleanly.
"""

import datetime
import json
import math
import os
import re
import sys
import threading
import time
import traceback

from javascript import require, On, globalThis

mineflayer = require('mineflayer')
pathfinder = require('mineflayer-pathfinder')
Vec3 = require('vec3').Vec3

Movements = pathfinder.Movements
GoalNear = pathfinder.goals.GoalNear
GoalNearXZ = pathfinder.goals.GoalNearXZ

HOST = 'localhost'
PORT = 25565
USERNAME = 'dunhambrad7@gmail.com'
AUTH = 'microsoft'

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILES_FOLDER = os.path.join(BASE_DIR, 'auth-cache')
LOG_DIR = os.path.join(BASE_DIR, 'Logs')
LOG_PATH = os.path.join(LOG_DIR, 'BradBendfinder1.txt')

# Mission coordinates.
TARGET_BLOCK = (10427, 63, 11608)
TARGET_POS = (10427.5, 63.0, 11608.5)

# Underground staircase geometry.  The spawn room is around y=16; the 1-wide
# staircase runs north (+z) at x=10473 from about z=11533 up to the surface at
# z=11581 (feet y=63).
STAIR_X = 10473.5
STAIR_BOTTOM_Z = 11531.5
STAIR_TOP_Z = 11581.5
STAIR_TOP_Y = 62.8

# Cobblestone house around the target.  Door is on the north wall (z=11605).
DOOR_X = 10426
DOOR_Z = 11605
DOOR_FRONT_POS = (10426.5, 64.0, 11604.5)
DOOR_INSIDE_POS = (10426.5, 63.0, 11607.0)

# Coarse surface route from the staircase exit to the house door.  Hints are
# on open grass on purpose; the local pathfinder plans between them and avoids
# the water/trees that surround the area.
SURFACE_ROUTE = [
    (10466, 11590),
    (10456, 11592),
    (10444, 11600),
    (10434, 11603),
    (10428, 11604),
]

ARRIVE_RADIUS = 2.4
WAYPOINT_TIMEOUT = 28.0
WAYPOINT_RETRIES = 2
SPAWN_TIMEOUT = 90.0
RESPAWN_WAIT_TIMEOUT = 35.0
MAX_SESSIONS = 3
RECONNECT_DELAY = 5.0
MAX_MISSION_ROUNDS = 4

BED_CONFIRM_PATTERN = re.compile(
    r'(respawn\s*point\s*set|spawn\s*point\s*set|'
    r'spawn\s*point.{0,20}\bset\b|\bset\b.{0,20}spawn\s*point)',
    re.IGNORECASE,
)

# mineflayer block searching needs a real JavaScript predicate; passing a
# Python predicate to bot.findBlocks silently matches nothing.
FIND_BLOCKS_JS = globalThis.eval("""(function (bot, names, maxDistance, count) {
  try {
    var wanted = {};
    for (var i = 0; i < names.length; i++) wanted[String(names[i])] = true;
    var found = bot.findBlocks({
      matching: function (block) {
        return !!block && !!wanted[String(block.name)];
      },
      maxDistance: maxDistance,
      count: count
    });
    return JSON.stringify(found.map(function (p) {
      return [Math.floor(p.x), Math.floor(p.y), Math.floor(p.z)];
    }));
  } catch (err) {
    return JSON.stringify({ error: String(err && err.message ? err.message : err) });
  }
})""")

COLLECT_BEDS_JS = globalThis.eval("""(function (bot, maxDistance, count) {
  try {
    var found = bot.findBlocks({
      matching: function (block) {
        if (!block) return false;
        var n = String(block.name);
        return n === 'bed' || n.endsWith('_bed');
      },
      maxDistance: maxDistance,
      count: count
    });
    var out = [];
    for (var i = 0; i < found.length; i++) {
      var p = found[i];
      var b = bot.blockAt(p);
      var meta = null;
      try { meta = bot.parseBedMetadata(b); } catch (e) {}
      out.push({
        x: Math.floor(p.x),
        y: Math.floor(p.y),
        z: Math.floor(p.z),
        name: b ? String(b.name) : null,
        part: meta ? meta.part : null,
        occupied: meta ? meta.occupied : null,
        facing: meta ? meta.facing : null
      });
    }
    return JSON.stringify(out);
  } catch (err) {
    return JSON.stringify({ error: String(err && err.message ? err.message : err) });
  }
})""")

HOSTILES_JS = globalThis.eval("""(function (bot) {
  try {
    var known = {
      zombie: 1, skeleton: 1, creeper: 1, spider: 1, cave_spider: 1,
      drowned: 1, husk: 1, stray: 1, witch: 1, enderman: 1, slime: 1,
      silverfish: 1, phantom: 1, zombified_piglin: 1, piglin_brute: 1,
      wither_skeleton: 1, blaze: 1, ghast: 1, magma_cube: 1, guardian: 1,
      elder_guardian: 1, shulker: 1, vindicator: 1, pillager: 1, ravager: 1,
      evoker: 1, vex: 1, breeze: 1, bogged: 1
    };
    var out = [];
    var entities = bot.entities || {};
    for (var k in entities) {
      try {
        var e = entities[k];
        if (!e || e === bot.entity) continue;
        var n = String(e.name || '?');
        var kind = String(e.kind || '?');
        if (kind !== 'Hostile mobs' && !known[n]) continue;
        out.push({
          name: n, kind: kind,
          x: e.position.x, y: e.position.y, z: e.position.z
        });
      } catch (inner) {}
    }
    return JSON.stringify(out);
  } catch (err) {
    return JSON.stringify({ error: String(err) });
  }
})""")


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
    try:
        return f'({pos[0]:.2f}, {pos[1]:.2f}, {pos[2]:.2f})'
    except Exception:
        pass
    try:
        return f'({float(pos.x):.2f}, {float(pos.y):.2f}, {float(pos.z):.2f})'
    except Exception:
        return str(pos)


def dist2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def dist3d(a, b):
    return math.sqrt(
        (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2
    )


def js_error_message(exc):
    js = getattr(exc, 'js', None)
    if js:
        try:
            first_line = str(js).strip().splitlines()[0]
        except Exception:
            first_line = str(js).strip()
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
        return bot.blockAt(Vec3(int(x), int(y), int(z)))
    except Exception:
        return None


def block_name(block):
    if block is None:
        return None
    try:
        return str(block.name)
    except Exception:
        return None


def block_description(block):
    if block is None:
        return 'None'
    name = block_name(block) or '?'
    pos = get_pos(block)
    return f'{name} at {fmt_pos(pos)}'


def is_passable_name(name):
    if name is None:
        return False
    low = name.lower()
    if low in (
        'air', 'cave_air', 'void_air', 'short_grass', 'tall_grass', 'grass',
        'fern', 'large_fern', 'dead_bush', 'torch', 'wall_torch', 'soul_torch',
        'redstone_wire', 'vine', 'water', 'lava', 'snow', 'light',
    ):
        return True
    if low.endswith('_banner') or low.endswith('_sign') or low.endswith('_button'):
        return True
    if low.endswith('_carpet') or low.endswith('_pressure_plate'):
        return True
    return False


def is_bed_block(block):
    name = block_name(block)
    if not name:
        return False
    return name == 'bed' or name.endswith('_bed')


def get_block_props(block):
    if block is None:
        return None
    try:
        getter = getattr(block, 'getProperties', None)
        if getter is not None:
            return getter()
    except Exception:
        pass
    return None


def props_open(props):
    if props is None:
        return None
    try:
        if isinstance(props, dict):
            return bool(props.get('open'))
    except Exception:
        pass
    for accessor in (
        lambda: props.open,
        lambda: props['open'],
    ):
        try:
            return bool(accessor())
        except Exception:
            pass
    try:
        text = str(props)
        if 'open: true' in text:
            return True
        if 'open: false' in text:
            return False
    except Exception:
        pass
    return None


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
    try:
        game_mode = bot.game.gameMode
    except Exception:
        game_mode = '?'
    logger.log(
        f'[env] pos={fmt_pos(get_pos(bot.entity))} health={health} food={food} '
        f'timeOfDay={time_of_day} day={day} raining={raining} thunder={storm} '
        f'gameMode={game_mode} spawnPoint={spawn_point}'
    )


def log_inventory(bot, logger):
    try:
        items = bot.inventory.items()
        summary = ', '.join(
            f'{item.name} x{item.count} (slot {item.slot})' for item in items
        )
        logger.log(f'[inventory] items=[{summary}]')
    except Exception as exc:
        logger.log(f'[inventory] could not read items: {exc}')
    try:
        held = bot.heldItem
        logger.log(
            f'[inventory] heldItem={None if held is None else str(held.name)} '
            f'quickBarSlot={bot.quickBarSlot}'
        )
    except Exception as exc:
        logger.log(f'[inventory] could not read held item: {exc}')
    try:
        hotbar = []
        for i in range(9):
            slot = bot.inventory.slots[36 + i]
            hotbar.append(None if slot is None else str(slot.name))
        logger.log(f'[inventory] hotbar={hotbar}')
    except Exception as exc:
        logger.log(f'[inventory] could not read hotbar: {exc}')


def log_nearby_hostiles(bot, logger, radius=14.0):
    origin = get_pos(bot.entity) or (0.0, 0.0, 0.0)
    try:
        raw = HOSTILES_JS(bot)
        hostiles = json.loads(str(raw))
    except Exception as exc:
        logger.log(f'[hostiles] query error: {exc}')
        return
    if isinstance(hostiles, dict):
        logger.log(f'[hostiles] query returned error: {hostiles.get("error")}')
        return
    near = []
    for mob in hostiles:
        try:
            pos = (float(mob['x']), float(mob['y']), float(mob['z']))
            d = dist3d(origin, pos)
            if d <= radius:
                near.append((d, str(mob.get('name')), pos))
        except Exception:
            continue
    near.sort(key=lambda item: item[0])
    if not near:
        logger.log(f'[hostiles] none within {radius:.0f} blocks of {fmt_pos(origin)}')
        return
    summary = ', '.join(
        f'{name} at {fmt_pos(pos)} d={d:.1f}' for d, name, pos in near[:15]
    )
    logger.log(f'[hostiles] {len(near)} within {radius:.0f} blocks: {summary}')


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
    try:
        movements.liquidCost = 100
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
        'allowParkour=False allowSprinting=True canOpenDoors=False '
        'maxDropDown=4 liquidCost=100'
    )
    return movements


def manual_walk_to(bot, state, logger, tx, tz, tolerance=0.35, timeout=30.0,
                   death_marker=None, allow_sprint=False, allow_jump=True,
                   auto_jump=False, label='walk'):
    """Direct-steer toward an X/Z point with stuck detection.

    Used for the 1-wide staircase approach, short exposed approaches, and the
    small house interior where direct steering is more predictable than full
    pathfinding.  auto_jump holds jump while moving (used for stair climbing).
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

            now = time.time()
            if jump_until and now >= jump_until:
                try:
                    bot.setControlState('jump', False)
                except Exception:
                    pass
                jump_until = 0.0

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
            if auto_jump:
                try:
                    bot.setControlState('jump', True)
                except Exception:
                    pass
            else:
                if jump_until and now < jump_until:
                    try:
                        bot.setControlState('jump', True)
                    except Exception:
                        pass

            if best_distance is None or distance < best_distance - 0.08:
                best_distance = distance
                last_progress = now
            elif (allow_jump and not auto_jump
                  and now - last_jump > 1.5 and now >= jump_until):
                try:
                    bot.setControlState('jump', True)
                    jump_until = now + 0.28
                    last_jump = now
                except Exception:
                    pass
            if now - last_progress > 9.0:
                logger.log(
                    f'[walk] stuck {label} at {fmt_pos(pos)} '
                    f'(target x={tx:.2f} z={tz:.2f}, dist={distance:.2f})'
                )
                break
            time.sleep(0.06)
    finally:
        stop_movement(bot)
    end_pos = get_pos(bot.entity)
    logger.log(
        f'[walk] did not reach {label}: {fmt_pos(end_pos)} '
        f'(elapsed={time.time() - start:.1f}s)'
    )
    return False


def ascend_staircase(bot, state, logger, death_marker):
    logger.section('[stage 1] Ascend staircase to the overworld surface')
    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[stage 1] FAILED: no player position available')
        return False
    logger.log(f'[stage 1] starting position {fmt_pos(pos)}')
    log_environment(bot, logger)

    if pos[1] >= 55.0:
        logger.log(
            f'[stage 1] already at y={pos[1]:.2f} (above staircase); '
            'skipping ascent'
        )
        return True

    # First move from the spawn room to the staircase approach at y=16.
    if dist2d(pos[0], pos[2], STAIR_X, STAIR_BOTTOM_Z) > 0.75 or abs(pos[1] - 16.0) > 1.6:
        if not manual_walk_to(
            bot, state, logger, STAIR_X, STAIR_BOTTOM_Z, tolerance=0.45,
            timeout=16.0, death_marker=death_marker, allow_sprint=False,
            allow_jump=True, auto_jump=False, label='staircase approach',
        ):
            pos = get_pos(bot.entity)
            logger.log(
                f'[stage 1] staircase approach incomplete at {fmt_pos(pos)}; '
                'continuing with direct climb steering'
            )

    # Climb the 1-wide staircase at x=10473.5 toward +z.  Each step is one
    # block up, so hold forward + jump while steering back to the centerline.
    start = time.time()
    timeout = 75.0
    last_log = 0.0
    last_progress = start
    best_ground_y = None
    best_z = None
    try:
        while time.time() - start < timeout:
            if is_aborted(state, death_marker):
                logger.log('[stage 1] aborted during staircase ascent')
                return False
            pos = get_pos(bot.entity)
            if pos is None:
                time.sleep(0.1)
                continue
            x, y, z = pos
            on_ground = bool(getattr(bot.entity, 'onGround', False))
            if on_ground and y >= STAIR_TOP_Y and z >= 11580.3:
                stop_movement(bot)
                logger.log(
                    f'[stage 1] RESULT: reached overworld surface at {fmt_pos(pos)} '
                    f'in {time.time() - start:.1f}s'
                )
                return True

            now = time.time()
            dx = STAIR_X - x
            dz = STAIR_TOP_Z - z
            yaw = math.atan2(-dx, -dz)
            try:
                bot.look(yaw, 0, True)
            except Exception:
                pass
            control_states(bot, forward=True, sprint=False, jump=True)

            if on_ground:
                if best_ground_y is None or y > best_ground_y + 0.15:
                    best_ground_y = y
                    last_progress = now
            if best_z is None or z > best_z + 0.15:
                best_z = z
                last_progress = now

            if now - last_log >= 2.5:
                logger.log(
                    f'[stage 1] climbing: pos={fmt_pos(pos)} '
                    f'ground_y={y if on_ground else "air"} z={z:.2f} '
                    f'elapsed={now - start:.1f}s'
                )
                last_log = now

            if now - last_progress > 9.0:
                logger.log(
                    f'[stage 1] no climb progress for 9s at {fmt_pos(pos)}; '
                    'stopping ascent attempt'
                )
                break
            time.sleep(0.06)
    finally:
        stop_movement(bot)

    end_pos = get_pos(bot.entity)
    ok = bool(end_pos and end_pos[1] >= STAIR_TOP_Y and end_pos[2] >= 11580.3)
    logger.log(
        f'[stage 1] RESULT: end position {fmt_pos(end_pos)} '
        f'elapsed={time.time() - start:.1f}s ok={ok}'
    )
    return ok


def navigate_waypoint(bot, state, logger, wx, wz, death_marker,
                      timeout=WAYPOINT_TIMEOUT, arrive=ARRIVE_RADIUS):
    pf = bot.pathfinder

    # Ensure the destination chunk has reached the client before pathfinding.
    chunk_start = time.time()
    while time.time() - chunk_start < 10.0:
        if is_aborted(state, death_marker):
            return False
        if safe_block_at(bot, wx, 64, wz) is not None:
            break
        time.sleep(0.25)

    pos = get_pos(bot.entity)
    if pos is None:
        return False
    start_dist = dist2d(pos[0], pos[2], wx, wz)
    if start_dist <= arrive:
        logger.log(
            f'[nav] already within {start_dist:.2f} of waypoint ({wx},{wz}) '
            f'at {fmt_pos(pos)}'
        )
        return True

    logger.log(
        f'[nav] pathfinder goal ({wx},{wz}) range={arrive:.1f} '
        f'from {fmt_pos(pos)} dist={start_dist:.1f}'
    )
    state['path_status'] = ''
    state['path_status_time'] = time.time()
    try:
        goal = GoalNearXZ(int(wx), int(wz), float(arrive))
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
            if d <= arrive + 0.3:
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
                logger.log(
                    f'[nav] pathfinder status=noPath at {fmt_pos(pos)} dist={d:.1f}'
                )
                break
            if status == 'timeout' and now - status_time > 2.0:
                logger.log(
                    f'[nav] pathfinder status=timeout at {fmt_pos(pos)} dist={d:.1f}'
                )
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
                    time.sleep(0.3)
                except Exception:
                    pass
                finally:
                    stop_movement(bot)
                last_progress = time.time()
                best = d
                if nudge_count >= 2:
                    logger.log('[nav] nudges did not help; abandoning waypoint attempt')
                    break
                state['path_status'] = ''
                state['path_status_time'] = time.time()
                try:
                    pf.setGoal(goal)
                except Exception as exc:
                    logger.log(f'[nav] re-setGoal error: {exc}')
                    break
            time.sleep(0.12)
    finally:
        stop_pathfinder(bot)
    end_pos = get_pos(bot.entity)
    logger.log(
        f'[nav] waypoint ({wx},{wz}) not reached in {time.time() - start:.1f}s: '
        f'ended at {fmt_pos(end_pos)}, last pf_status='
        f'{state.get("path_status", "")!r}'
    )
    return False


def travel_to_target_area(bot, state, logger, death_marker):
    logger.section('[stage 2] Travel to target coordinates 10427, 63, 11608')
    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[stage 2] FAILED: no player position')
        return False
    logger.log(f'[stage 2] starting surface travel from {fmt_pos(pos)}')
    log_nearby_hostiles(bot, logger)

    # If somehow already inside/near the house, skip the surface route.
    if (10424.0 <= pos[0] <= 10430.0 and 11605.0 <= pos[2] <= 11611.0
            and 60.0 <= pos[1] <= 67.0):
        logger.log(f'[stage 2] already at target house area: {fmt_pos(pos)}')
        return True

    for index, (hx, hz) in enumerate(SURFACE_ROUTE, start=1):
        if is_aborted(state, death_marker):
            return False
        pos = get_pos(bot.entity)
        if pos is None:
            time.sleep(0.2)
            continue
        current_distance = dist2d(pos[0], pos[2], hx, hz)
        if current_distance <= ARRIVE_RADIUS:
            logger.log(
                f'[stage 2] hint {index}/{len(SURFACE_ROUTE)} ({hx},{hz}) '
                f'already within {current_distance:.2f} at {fmt_pos(pos)}'
            )
            continue

        reached = False
        for attempt in range(1, WAYPOINT_RETRIES + 1):
            if is_aborted(state, death_marker):
                return False
            logger.log(
                f'[stage 2] hint {index}/{len(SURFACE_ROUTE)} ({hx},{hz}) '
                f'attempt {attempt}/{WAYPOINT_RETRIES} dist={current_distance:.1f}'
            )
            if navigate_waypoint(
                bot, state, logger, hx, hz, death_marker,
                timeout=WAYPOINT_TIMEOUT if attempt == 1 else 16.0,
            ):
                reached = True
                break
            if is_aborted(state, death_marker):
                return False
            logger.log(f'[stage 2] fallback direct walk toward hint ({hx},{hz})')
            manual_walk_to(
                bot, state, logger, hx, hz, tolerance=2.0, timeout=6.0,
                death_marker=death_marker, allow_sprint=True, allow_jump=True,
                auto_jump=False, label=f'hint {index} fallback',
            )
            pos = get_pos(bot.entity)
            if pos is not None:
                current_distance = dist2d(pos[0], pos[2], hx, hz)
                if current_distance <= ARRIVE_RADIUS + 0.6:
                    reached = True
                    break
        if not reached:
            logger.log(
                f'[stage 2] WARNING: could not reach hint {index} ({hx},{hz}); '
                'continuing to next hint'
            )

    # Finish in front of the house door.
    pos = get_pos(bot.entity)
    logger.log(f'[stage 2] route finished at {fmt_pos(pos)}; moving to door front')
    if not manual_walk_to(
        bot, state, logger, DOOR_FRONT_POS[0], DOOR_FRONT_POS[2],
        tolerance=0.32, timeout=12.0, death_marker=death_marker,
        allow_sprint=False, allow_jump=True, auto_jump=False,
        label='house door front',
    ):
        pos = get_pos(bot.entity)
        if pos is None or dist2d(pos[0], pos[2], DOOR_FRONT_POS[0], DOOR_FRONT_POS[2]) > 1.2:
            # Last resort: pathfinder to the door front.
            navigate_waypoint(
                bot, state, logger, int(DOOR_X), int(DOOR_Z - 1), death_marker,
                timeout=14.0, arrive=1.5,
            )
            manual_walk_to(
                bot, state, logger, DOOR_FRONT_POS[0], DOOR_FRONT_POS[2],
                tolerance=0.45, timeout=8.0, death_marker=death_marker,
                allow_sprint=False, allow_jump=True, auto_jump=False,
                label='house door front retry',
            )
    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[stage 2] FAILED: no position at house')
        return False
    door_dist = dist2d(pos[0], pos[2], DOOR_FRONT_POS[0], DOOR_FRONT_POS[2])
    logger.log(
        f'[stage 2] RESULT: at house door front {fmt_pos(pos)} '
        f'door_front_error={door_dist:.2f}'
    )
    return door_dist <= 2.0


def open_house_door(bot, state, logger, death_marker):
    logger.section('[stage 3] Open house door and reach target inside')
    door_blocks = []
    for y in (64, 65):
        block = safe_block_at(bot, DOOR_X, y, DOOR_Z)
        logger.log(f'[door] block at ({DOOR_X},{y},{DOOR_Z}): {block_description(block)}')
        name = block_name(block)
        if name and 'door' in name.lower():
            door_blocks.append((y, block))
    if not door_blocks:
        logger.log('[door] expected door blocks missing; searching nearby for oak_door')
        try:
            raw = FIND_BLOCKS_JS(bot, ['oak_door'], 8.0, 20)
            coords = json.loads(str(raw))
            if isinstance(coords, list):
                for cx, cy, cz in coords:
                    block = safe_block_at(bot, cx, cy, cz)
                    if block is not None:
                        door_blocks.append((cy, block))
                        logger.log(f'[door] found door block {block_description(block)}')
        except Exception as exc:
            logger.log(f'[door] search error: {exc}')
    if not door_blocks:
        logger.log('[door] FAILED: no door block found')
        return False

    lower = None
    for y, block in door_blocks:
        if y == 64:
            lower = block
            break
    if lower is None:
        lower = door_blocks[0][1]

    props_before = get_block_props(lower)
    open_before = props_open(props_before)
    logger.log(
        f'[door] lower door state before: open={open_before} props={props_before}'
    )
    if open_before is True:
        logger.log('[door] door is already open')
        return True

    for attempt in range(1, 5):
        if is_aborted(state, death_marker):
            logger.log('[door] aborted while opening door')
            return False
        # Alternate between lower and upper halves if the first clicks do not open it.
        target_y = 64 if attempt in (1, 3) else 65
        block = safe_block_at(bot, DOOR_X, target_y, DOOR_Z)
        if block is None or 'door' not in (block_name(block) or '').lower():
            block = lower
            target_y = 64
        logger.log(
            f'[door] attempt {attempt}/4: right-clicking '
            f'{block_description(block)} from north face'
        )
        try:
            bot.activateBlock(block, Vec3(0, 0, -1))
            logger.log('[door] activateBlock packet sent')
        except Exception as exc:
            logger.log(f'[door] activateBlock error: {js_error_message(exc)}')
        time.sleep(0.65)
        check = safe_block_at(bot, DOOR_X, 64, DOOR_Z)
        props_after = get_block_props(check)
        open_after = props_open(props_after)
        logger.log(
            f'[door] state after attempt {attempt}: open={open_after} props={props_after}'
        )
        if open_after is True:
            logger.log('[door] RESULT: door opened successfully')
            return True
        time.sleep(0.35)

    logger.log('[door] FAILED: door did not open after 4 attempts')
    return False


def enter_house_and_reach_target(bot, state, logger, death_marker):
    for attempt in range(1, 3):
        if is_aborted(state, death_marker):
            return False
        pos = get_pos(bot.entity)
        if pos is None:
            return False
        # Make sure we are centered in front of the door before opening/entering.
        if dist2d(pos[0], pos[2], DOOR_FRONT_POS[0], DOOR_FRONT_POS[2]) > 0.55:
            logger.log(
                f'[enter] attempt {attempt}: centering at door front from {fmt_pos(pos)}'
            )
            manual_walk_to(
                bot, state, logger, DOOR_FRONT_POS[0], DOOR_FRONT_POS[2],
                tolerance=0.30, timeout=10.0, death_marker=death_marker,
                allow_sprint=False, allow_jump=True, auto_jump=False,
                label=f'door front center attempt {attempt}',
            )
        if not open_house_door(bot, state, logger, death_marker):
            logger.log(f'[enter] attempt {attempt}: could not open door')
            time.sleep(0.5)
            continue

        logger.log(f'[enter] attempt {attempt}: walking through doorway')
        walked_in = manual_walk_to(
            bot, state, logger, DOOR_INSIDE_POS[0], DOOR_INSIDE_POS[2],
            tolerance=0.48, timeout=13.0, death_marker=death_marker,
            allow_sprint=False, allow_jump=True, auto_jump=False,
            label=f'through doorway attempt {attempt}',
        )
        pos = get_pos(bot.entity)
        logger.log(f'[enter] after doorway walk: {fmt_pos(pos)} walked_in={walked_in}')

        reached_target = manual_walk_to(
            bot, state, logger, TARGET_POS[0], TARGET_POS[2],
            tolerance=0.34, timeout=9.0, death_marker=death_marker,
            allow_sprint=False, allow_jump=False, auto_jump=False,
            label=f'inside to target attempt {attempt}',
        )
        pos = get_pos(bot.entity)
        if pos is None:
            continue
        inside_error = dist2d(pos[0], pos[2], TARGET_POS[0], TARGET_POS[2])
        logger.log(
            f'[enter] attempt {attempt}: position={fmt_pos(pos)} '
            f'target_error={inside_error:.2f} y_error={pos[1] - TARGET_POS[1]:.2f}'
        )
        if inside_error <= 1.0 and 61.5 <= pos[1] <= 65.0:
            logger.log('[enter] RESULT: inside house near target coordinates')
            return True

        # Pathfinder fallback through the open door to the exact interior goal.
        logger.log('[enter] manual entry did not land on target; trying pathfinder GoalNear')
        pf = bot.pathfinder
        state['path_status'] = ''
        state['path_status_time'] = time.time()
        try:
            goal = GoalNear(TARGET_BLOCK[0], TARGET_BLOCK[1], TARGET_BLOCK[2], 1)
            pf.setGoal(goal)
        except Exception as exc:
            logger.log(f'[enter] GoalNear setup error: {exc}')
            continue
        start = time.time()
        while time.time() - start < 14.0:
            if is_aborted(state, death_marker):
                break
            pos = get_pos(bot.entity)
            if pos is None:
                time.sleep(0.15)
                continue
            err = dist3d(pos, TARGET_POS)
            if err <= 1.2:
                logger.log(
                    f'[enter] pathfinder reached target vicinity at {fmt_pos(pos)} '
                    f'err={err:.2f}'
                )
                break
            if state.get('path_status') in ('noPath', 'timeout') and (
                time.time() - state.get('path_status_time', 0.0) > 1.5
            ):
                logger.log(
                    f'[enter] pathfinder {state.get("path_status")} at {fmt_pos(pos)}'
                )
                break
            time.sleep(0.15)
        stop_pathfinder(bot)
        pos = get_pos(bot.entity)
        if pos is not None:
            inside_error = dist2d(pos[0], pos[2], TARGET_POS[0], TARGET_POS[2])
            logger.log(
                f'[enter] after pathfinder fallback: {fmt_pos(pos)} '
                f'target_error={inside_error:.2f}'
            )
            if inside_error <= 1.2 and 61.5 <= pos[1] <= 65.0:
                logger.log('[enter] RESULT: inside house near target coordinates')
                return True
        time.sleep(0.5)

    logger.log('[enter] FAILED: could not reach target inside house')
    return False


def discover_beds(bot, state, logger, max_distance=24.0):
    logger.log(f'[bed] searching for beds within {max_distance:.0f} blocks of bot')
    try:
        raw = COLLECT_BEDS_JS(bot, float(max_distance), 2000)
        result = json.loads(str(raw))
    except Exception as exc:
        logger.log(f'[bed] findBlocks error: {js_error_message(exc)}')
        result = None
    if isinstance(result, dict):
        logger.log(f'[bed] findBlocks returned error: {result.get("error")}')
        result = None
    if not result:
        logger.log('[bed] no beds found in initial search; widening radius to 64 blocks')
        try:
            raw = COLLECT_BEDS_JS(bot, 64.0, 5000)
            result = json.loads(str(raw))
        except Exception as exc:
            logger.log(f'[bed] wide findBlocks error: {js_error_message(exc)}')
            result = None
        if isinstance(result, dict):
            logger.log(f'[bed] wide findBlocks error: {result.get("error")}')
            result = None
    if not result:
        logger.log('[bed] RESULT: no bed blocks found')
        return []

    candidates = []
    for entry in result:
        try:
            x = int(entry['x'])
            y = int(entry['y'])
            z = int(entry['z'])
            d_target = dist3d((x + 0.5, y, z + 0.5), TARGET_POS)
            bot_pos = get_pos(bot.entity)
            d_bot = dist3d((x + 0.5, y, z + 0.5), bot_pos) if bot_pos else -1.0
            candidates.append({
                'x': x, 'y': y, 'z': z,
                'name': entry.get('name'),
                'part': entry.get('part'),
                'occupied': entry.get('occupied'),
                'facing': entry.get('facing'),
                'd_target': d_target,
                'd_bot': d_bot,
            })
        except Exception:
            continue
    candidates.sort(key=lambda c: (c['d_target'], c['d_bot']))
    logger.log(f'[bed] found {len(candidates)} bed block(s)')
    for index, c in enumerate(candidates[:20], start=1):
        logger.log(
            f'[bed] candidate #{index}: {c["name"]} at ({c["x"]},{c["y"]},{c["z"]}) '
            f'dist_to_target={c["d_target"]:.2f} dist_to_bot={c["d_bot"]:.2f} '
            f'part={c["part"]} occupied={c["occupied"]} facing={c["facing"]}'
        )
    return candidates


def choose_nearest_bed_group(candidates):
    if not candidates:
        return [], None
    nearest = candidates[0]
    group = []
    for c in candidates:
        d = math.sqrt(
            (c['x'] - nearest['x']) ** 2
            + (c['y'] - nearest['y']) ** 2
            + (c['z'] - nearest['z']) ** 2
        )
        if d <= 1.5:
            group.append(c)
    group.sort(key=lambda c: c['d_target'])
    return group, nearest


def find_bed_stand_point(bot, group):
    stand_points = []
    for c in group:
        bx, by, bz = c['x'], c['y'], c['z']
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            sx, sy, sz = bx + dx, by, bz + dz
            here = safe_block_at(bot, sx, sy, sz)
            above = safe_block_at(bot, sx, sy + 1, sz)
            below = safe_block_at(bot, sx, sy - 1, sz)
            if here is None or above is None or below is None:
                continue
            if (is_passable_name(block_name(here))
                    and is_passable_name(block_name(above))
                    and not is_passable_name(block_name(below))):
                point = (sx + 0.5, float(sy), sz + 0.5)
                stand_points.append((dist3d(point, TARGET_POS), point))
    stand_points.sort(key=lambda item: item[0])
    return stand_points


def select_empty_hotbar_slot(bot, logger):
    try:
        for i in range(9):
            slot = bot.inventory.slots[36 + i]
            if slot is None:
                try:
                    bot.setQuickBarSlot(i)
                    time.sleep(0.2)
                    logger.log(
                        f'[bed] selected empty hotbar slot {i}; '
                        f'quickBarSlot={bot.quickBarSlot}'
                    )
                    return i
                except Exception as exc:
                    logger.log(f'[bed] could not select hotbar slot {i}: {exc}')
                    return None
    except Exception as exc:
        logger.log(f'[bed] could not inspect hotbar slots: {exc}')
    return None


def wake_if_sleeping(bot, logger):
    try:
        sleeping = bool(bot.isSleeping)
    except Exception:
        sleeping = False
    if not sleeping:
        return
    logger.log('[bed] bot is sleeping; waking up before declaring success')
    try:
        bot.wake()
    except Exception as exc:
        logger.log(f'[bed] wake error: {js_error_message(exc)}')
    time.sleep(0.5)
    try:
        logger.log(f'[bed] isSleeping after wake={bool(bot.isSleeping)}')
    except Exception:
        pass


def claim_nearest_bed(bot, state, logger, death_marker):
    logger.section('[stage 4] Find nearest bed and claim it')
    candidates = discover_beds(bot, state, logger)
    if not candidates:
        logger.log('[stage 4] FAILED: no bed found')
        return False, None
    group, nearest = choose_nearest_bed_group(candidates)
    logger.log(
        f'[bed] nearest bed selected: {nearest["name"]} at '
        f'({nearest["x"]},{nearest["y"]},{nearest["z"]}), '
        f'dist_to_target={nearest["d_target"]:.2f}; group size={len(group)}: '
        f'{[ (c["x"], c["y"], c["z"]) for c in group ]}'
    )

    stand_points = find_bed_stand_point(bot, group)
    if stand_points:
        logger.log(
            '[bed] passable standing spots adjacent to bed: '
            + ', '.join(f'{fmt_pos(p)} d={d:.2f}' for d, p in stand_points[:6])
        )
        _, chosen = stand_points[0]
    else:
        chosen = TARGET_POS
        logger.log(
            f'[bed] no adjacent standing spot detected; using target {fmt_pos(chosen)}'
        )

    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[stage 4] FAILED: no player position')
        return False, nearest
    if dist2d(pos[0], pos[2], chosen[0], chosen[2]) > 0.55 or abs(pos[1] - chosen[1]) > 1.2:
        logger.log(
            f'[bed] repositioning from {fmt_pos(pos)} to bedside {fmt_pos(chosen)}'
        )
        manual_walk_to(
            bot, state, logger, chosen[0], chosen[2], tolerance=0.30,
            timeout=9.0, death_marker=death_marker, allow_sprint=False,
            allow_jump=False, auto_jump=False, label='bedside position',
        )
    pos = get_pos(bot.entity)
    logger.log(f'[bed] at bedside position {fmt_pos(pos)}')

    select_empty_hotbar_slot(bot, logger)

    # Order bed halves nearest first; click lower/foot part first since either
    # half of a bed sets the respawn point in vanilla Minecraft.
    click_order = sorted(group, key=lambda c: (c['d_target'], c['y']))
    max_attempts = 6
    attempt = 0
    for pass_index in range(3):
        for cand in click_order:
            if attempt >= max_attempts:
                break
            if is_aborted(state, death_marker):
                logger.log('[bed] aborted while attempting to claim bed')
                return False, nearest
            attempt += 1
            pos = get_pos(bot.entity)
            if pos is None:
                time.sleep(0.1)
                continue
            # Re-check the block is still a bed before clicking.
            block = safe_block_at(bot, cand['x'], cand['y'], cand['z'])
            if not is_bed_block(block):
                logger.log(
                    f'[bed] attempt {attempt}: block at '
                    f'({cand["x"]},{cand["y"]},{cand["z"]}) is no longer a bed: '
                    f'{block_description(block)}'
                )
                continue
            d_bed = dist3d(
                pos,
                (cand['x'] + 0.5, cand['y'] + 0.5, cand['z'] + 0.5),
            )
            logger.log(
                f'[bed] claim attempt {attempt}/{max_attempts} (pass {pass_index + 1}): '
                f'right-clicking {block_description(block)} from {fmt_pos(pos)} '
                f'dist={d_bed:.2f}'
            )
            state['respawn_confirmed'] = False
            state['last_respawn_msg'] = None
            state['sleep_seen'] = False
            try:
                bot.lookAt(
                    Vec3(cand['x'] + 0.5, cand['y'] + 0.55, cand['z'] + 0.5),
                    True,
                )
                time.sleep(0.18)
                bot.activateBlock(
                    block,
                    Vec3(0, 1, 0),
                    Vec3(0.5, 0.5625, 0.5),
                )
                logger.log('[bed] activateBlock packet sent')
            except Exception as exc:
                logger.log(f'[bed] activateBlock error: {js_error_message(exc)}')

            deadline = time.time() + 2.2
            while time.time() < deadline:
                if state.get('respawn_confirmed'):
                    break
                try:
                    if bool(bot.isSleeping):
                        state['sleep_seen'] = True
                except Exception:
                    pass
                if state.get('sleep_seen') and time.time() > deadline - 1.2:
                    break
                time.sleep(0.1)

            if state.get('respawn_confirmed'):
                msg = state.get('last_respawn_msg')
                logger.log(f'[bed] server confirmation observed: {msg!r}')
                logger.log(
                    f'[bed] RESULT: nearest bed respawn claimed at '
                    f'({cand["x"]},{cand["y"]},{cand["z"]}) '
                    f'({cand["name"]})'
                )
                wake_if_sleeping(bot, logger)
                return True, cand
            if state.get('sleep_seen'):
                # Entering sleep only happens after the server accepts the bed
                # interaction, which sets the respawn point in the same action.
                logger.log(
                    '[bed] bot entered sleep after clicking bed (bed use accepted); '
                    'no separate respawn chat line observed'
                )
                logger.log(
                    f'[bed] RESULT: nearest bed respawn claimed at '
                    f'({cand["x"]},{cand["y"]},{cand["z"]}) '
                    f'({cand["name"]}) via accepted sleep interaction'
                )
                wake_if_sleeping(bot, logger)
                return True, cand
            logger.log(
                f'[bed] attempt {attempt}: no respawn confirmation after 2.2s'
            )
            # Slight repositioning nudge for the next attempt if needed.
            pos2 = get_pos(bot.entity)
            if pos2 is not None and dist3d(
                pos2, (cand['x'] + 0.5, cand['y'] + 0.5, cand['z'] + 0.5)
            ) > 3.5:
                logger.log('[bed] too far from bed; walking closer')
                manual_walk_to(
                    bot, state, logger, chosen[0], chosen[2], tolerance=0.30,
                    timeout=7.0, death_marker=death_marker, allow_sprint=False,
                    allow_jump=False, auto_jump=False, label='bedside retry',
                )
            time.sleep(0.25)
        if attempt >= max_attempts:
            break

    logger.log(
        f'[stage 4] FAILED: could not claim bed after {attempt} attempt(s)'
    )
    return False, nearest


def run_mission(bot, state, logger, death_marker, session_attempt):
    logger.section(
        f'MISSION START (BradBedfinder3 session {session_attempt}, '
        f'death_count={death_marker})'
    )
    time.sleep(1.0)
    if is_aborted(state, death_marker):
        return False
    log_environment(bot, logger)
    log_inventory(bot, logger)

    pos = get_pos(bot.entity)
    if pos is None:
        logger.log('[mission] FAILED: no player position after spawn')
        return False

    # Resume support: respawns can place the bot in the lower room (old bed),
    # on the surface near the staircase, or (after claiming) inside the house.
    in_lower_room = (
        14.0 <= pos[1] <= 22.0
        and 10465.0 <= pos[0] <= 10485.0
        and 11520.0 <= pos[2] <= 11535.0
    )
    on_staircase = (
        14.0 <= pos[1] < 63.0
        and abs(pos[0] - STAIR_X) <= 1.2
        and 11530.0 <= pos[2] <= 11582.0
    )
    inside_house = (
        10424.0 <= pos[0] <= 10430.0
        and 11605.0 <= pos[2] <= 11611.0
        and 61.0 <= pos[1] <= 65.5
    )

    if in_lower_room or on_staircase:
        if not ascend_staircase(bot, state, logger, death_marker):
            logger.log('[mission] FAILED in stage 1 (ascend staircase)')
            return False
        if is_aborted(state, death_marker):
            return False
    else:
        logger.log(
            f'[mission] not in lower room/staircase (pos={fmt_pos(pos)}); '
            'skipping stage 1 ascent'
        )

    if inside_house:
        logger.log('[mission] already inside target house; skipping stage 2-3 travel')
        if not enter_house_and_reach_target_if_needed(
            bot, state, logger, death_marker
        ):
            logger.log('[mission] FAILED in stage 3 (reach target inside house)')
            return False
        if is_aborted(state, death_marker):
            return False
    else:
        if not travel_to_target_area(bot, state, logger, death_marker):
            logger.log('[mission] FAILED in stage 2 (travel to target area)')
            return False
        if is_aborted(state, death_marker):
            return False
        if not enter_house_and_reach_target(bot, state, logger, death_marker):
            logger.log('[mission] FAILED in stage 3 (enter house / target)')
            return False
        if is_aborted(state, death_marker):
            return False

    ok, claimed_bed = claim_nearest_bed(bot, state, logger, death_marker)
    if not ok:
        logger.log('[mission] FAILED in stage 4 (claim nearest bed)')
        return False
    if is_aborted(state, death_marker):
        return False

    logger.section('[stage 5] Declare success and log out')
    pos = get_pos(bot.entity)
    bed_text = (
        f'{claimed_bed["name"]} at '
        f'({claimed_bed["x"]}, {claimed_bed["y"]}, {claimed_bed["z"]})'
        if claimed_bed else 'nearest bed'
    )
    success_chat = (
        f'Success! BradBedfinder3 reached 10427, 63, 11608, ascended the '
        f'overworld staircase, and claimed {bed_text}. Logging out.'
    )
    logger.log(f'[success] position={fmt_pos(pos)} claimed_bed={bed_text}')
    try:
        bot.chat(success_chat)
        logger.log(f'[success] chat sent: {success_chat}')
    except Exception as exc:
        logger.log(f'[success] chat error: {exc}')
    time.sleep(1.5)
    logger.log(
        '[result] SUCCESS: staircase ascent -> travel to 10427, 63, 11608 -> '
        'nearest bed claimed -> success declared; logging out now'
    )
    state['mission_complete'] = True
    return True


def enter_house_and_reach_target_if_needed(bot, state, logger, death_marker):
    """Skip door/target stage when the bot is already at the target inside."""
    pos = get_pos(bot.entity)
    if pos is None:
        return False
    err = dist2d(pos[0], pos[2], TARGET_POS[0], TARGET_POS[2])
    inside = (
        err <= 1.2
        and 61.0 <= pos[1] <= 65.5
        and 10424.0 <= pos[0] <= 10430.0
        and 11605.0 <= pos[2] <= 11611.0
    )
    if inside:
        logger.log(
            f'[stage 3] already at target vicinity {fmt_pos(pos)} err={err:.2f}; '
            'skipping door entry'
        )
        return True
    return enter_house_and_reach_target(bot, state, logger, death_marker)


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
        f'[mission] target_block={TARGET_BLOCK} target_pos={TARGET_POS} '
        f'stair=({STAIR_X},y16->{STAIR_TOP_Y},{STAIR_BOTTOM_Z}->{STAIR_TOP_Z}) '
        f'house_door=({DOOR_X},y64,{DOOR_Z}) surface_route={SURFACE_ROUTE}'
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
        'last_food': None,
        'kicked': False,
        'respawn_confirmed': False,
        'last_respawn_msg': None,
        'sleep_seen': False,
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
                    bot.chat('BradBedfinder3 starting mission')
                    safe_log('[chat] sent: BradBedfinder3 starting mission')
                except Exception as exc:
                    safe_log(f'[chat] startup chat error: {exc}')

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
            previous_food = state.get('last_food')
            state['last_health'] = health
            state['last_food'] = food
            if (previous is None or abs(health - previous) >= 0.5
                    or health <= 0.0 or previous_food != food):
                safe_log(f'[event] health={health:.1f} food={food}')

        @On(bot, 'messagestr')
        def on_messagestr(*args):
            try:
                message = str(args[0]) if args else ''
                position = str(args[1]) if len(args) > 1 else ''
                if len(message) > 400:
                    message = message[:400] + '...'
                safe_log(f'[chat] ({position}) {message}')
                if BED_CONFIRM_PATTERN.search(message):
                    state['respawn_confirmed'] = True
                    state['last_respawn_msg'] = message
                    safe_log('[bed] respawn confirmation pattern matched chat message')
            except Exception:
                pass

        @On(bot, 'path_update')
        def on_path_update(*args):
            try:
                results = args[0]
                if isinstance(results, dict):
                    status = str(results.get('status', ''))
                else:
                    status = str(getattr(results, 'status', ''))
                state['path_status'] = status
                state['path_status_time'] = time.time()
                safe_log(f'[pathfinder] path_update status={status}')
            except Exception as exc:
                safe_log(f'[pathfinder] path_update handler error: {exc}')

        @On(bot, 'goal_reached')
        def on_goal_reached(*args):
            safe_log('[pathfinder] goal_reached')

        @On(bot, 'spawnReset')
        def on_spawn_reset(*args):
            safe_log('[event] spawnReset received')

        @On(bot, 'sleep')
        def on_sleep(*args):
            state['sleep_seen'] = True
            safe_log('[event] sleep started')

        @On(bot, 'wake')
        def on_wake(*args):
            safe_log('[event] woke up')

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

        logger.log(f'[startup] waiting up to {SPAWN_TIMEOUT:.0f}s for spawn...')
        if not wait_for(
            lambda: spawned_event.is_set() or state['disconnected'],
            SPAWN_TIMEOUT,
            interval=0.25,
        ):
            logger.log('[startup] FAILED: timed out waiting for spawn')
            cleanup_bot(bot, logger)
            return 'spawn_timeout'
        if state['disconnected'] or not spawned_event.is_set():
            logger.log('[startup] FAILED: disconnected before spawn')
            return 'disconnected_before_spawn'

        try:
            configure_pathfinder(bot, logger)
        except Exception as exc:
            logger.log(f'[startup] configure_pathfinder error: {exc}')
            logger.log(traceback.format_exc())
            cleanup_bot(bot, logger)
            return 'pathfinder_setup_error'

        time.sleep(1.5)
        mission_round = 0
        while not state['disconnected'] and not state['mission_complete']:
            mission_round += 1
            if mission_round > MAX_MISSION_ROUNDS:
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
                    'retrying mission from current position'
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
        f'BradBedfinder3 run start {datetime.datetime.now().isoformat(timespec="seconds")}'
    )
    logger.log(
        'Mission steps: (1) walk up nearby staircase to overworld '
        '(2) travel to 10427, 63, 11608 (3) claim nearest bed '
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
            f'BradBedfinder3 run finished: result={final_result} '
            f'at {datetime.datetime.now().isoformat(timespec="seconds")}'
        )
    finally:
        logger.log(f'[main] exiting with result={final_result}')
    return 0 if final_result == 'success' else 1


def shutdown_bridge():
    """Stop the Node bridge and flush logs without hanging on atexit."""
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
