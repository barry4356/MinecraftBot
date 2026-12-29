"""BradBedfinder2: search nearby for a bed, set it as spawn, and sleep ASAP."""

import json
import math
import random
import threading
import time

from javascript import require, On, globalThis

mineflayer = require('mineflayer')

try:
    Vec3 = require('vec3').Vec3
except Exception as _vec3_error:
    Vec3 = None
    print(f'vec3 unavailable: {_vec3_error}', flush=True)

try:
    pathfinder = require('mineflayer-pathfinder')
    Movements = pathfinder.Movements
    GoalNear = pathfinder.goals.GoalNear
except Exception as _pathfinder_error:
    pathfinder = None
    Movements = None
    GoalNear = None
    print(f'mineflayer-pathfinder unavailable: {_pathfinder_error}', flush=True)

HOST = 'localhost'
PORT = 25565
USERNAME = 'dunhambrad7@gmail.com'
AUTH = 'microsoft'
PROFILES_FOLDER = './auth-cache'   # tokens are cached here

# Wandering/search settings
WANDER_RADIUS = 85.0
TURN_BACK_DISTANCE = 92.0
TURN_BACK_TARGET_RADIUS = 45.0
MIN_TARGET_DISTANCE = 8.0
ARRIVE_DISTANCE = 2.5
MAX_TARGET_AGE = 25.0
LOOP_INTERVAL = 0.2

# Bed search and sleep settings
BED_SEARCH_RADIUS = 80.0
BED_SCAN_INTERVAL = 1.0
BED_NEAR_XZ = 3.0
BED_NEAR_Y = 2.0
BED_LEAVE_DISTANCE = 4.5
BED_IGNORE_SECONDS = 45.0
BED_ACTIVATE_RETRY = 15.0
NIGHT_START = 12541
NIGHT_END = 23458
PATHFINDER_STUCK_TIME = 8.0
DIRECT_APPROACH_TIMEOUT = 35.0
DIRECT_STUCK_GIVEUP = 12.0

# JS helpers (constructed in Node so callbacks stay on the JS side).
find_beds_js = None
call_async_js = None
try:
    find_beds_js = globalThis.eval("""(function (bot, maxDistance) {
      try {
        var found = bot.findBlocks({
          matching: function (block) {
            return !!block && typeof block.name === 'string' &&
              (block.name === 'bed' || block.name.endsWith('_bed'));
          },
          maxDistance: maxDistance,
          count: 96
        });
        return JSON.stringify(found.map(function (p) {
          return [Math.floor(p.x), Math.floor(p.y), Math.floor(p.z)];
        }));
      } catch (err) {
        return JSON.stringify({ error: String(err && err.message ? err.message : err) });
      }
    })""")
    call_async_js = globalThis.eval("""(function (owner, method, arg) {
      globalThis.__bradAsyncStatus = 'pending';
      globalThis.__bradAsyncError = '';
      try {
        Promise.resolve(owner[method](arg)).then(
          function () { globalThis.__bradAsyncStatus = 'ok'; },
          function (err) {
            globalThis.__bradAsyncStatus = 'error';
            globalThis.__bradAsyncError = String(err && err.message ? err.message : err);
          }
        );
      } catch (err) {
        globalThis.__bradAsyncStatus = 'error';
        globalThis.__bradAsyncError = String(err && err.message ? err.message : err);
      }
    })""")
except Exception as exc:
    print(f'Could not initialize JS helpers: {exc}', flush=True)


def distance_2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def choose_target(spawn_x, spawn_z):
    angle = random.uniform(0, 2 * math.pi)
    radius = random.uniform(MIN_TARGET_DISTANCE, WANDER_RADIUS)
    return (
        spawn_x + math.cos(angle) * radius,
        spawn_z + math.sin(angle) * radius,
    )


def get_bot_pos(bot):
    try:
        pos = bot.entity.position
        if pos is None:
            return None
        return float(pos.x), float(pos.y), float(pos.z)
    except Exception:
        return None


def get_spawn_point(bot):
    try:
        point = getattr(bot, 'spawnPoint', None)
        if point is None:
            return None
        try:
            return f'({float(point.x):.1f}, {float(point.y):.1f}, {float(point.z):.1f})'
        except Exception:
            return str(point)
    except Exception:
        return None


def get_block_at(bot, x, y, z):
    if Vec3 is None:
        return None
    try:
        return bot.blockAt(Vec3.new(int(x), int(y), int(z)))
    except Exception:
        return None


def is_bed_block(block):
    if block is None:
        return False
    try:
        name = str(block.name)
        return name == 'bed' or name.endswith('_bed')
    except Exception:
        return False


def get_time_info(bot):
    time_of_day = 0
    day = 0
    raining = False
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
        pass
    try:
        thunder = int(bot.thunderState)
    except Exception:
        thunder = 0
    return time_of_day, day, bool(raining and thunder > 0)


def stop_movement(bot):
    try:
        bot.clearControlStates()
    except Exception:
        pass
    for state in ('forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak'):
        try:
            bot.setControlState(state, False)
        except Exception:
            pass


def stop_pathfinder(bot):
    try:
        bot.pathfinder.setGoal(None)
    except Exception:
        pass


def setup_pathfinder(bot):
    if pathfinder is None:
        return False
    try:
        bot.pathfinder
    except Exception:
        return False
    try:
        movements = Movements(bot)
        movements.canDig = False
        movements.allow1by1towers = False
        movements.allowParkour = False
        movements.allowSprinting = True
        movements.canOpenDoors = True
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
        return True
    except Exception as exc:
        print(f'Pathfinder setup failed: {exc}', flush=True)
        return False


def set_bed_goal(bot, bed):
    if GoalNear is None:
        return False
    try:
        x, y, z = bed
        bot.pathfinder.setGoal(GoalNear(x, y, z, 2.0))
        return True
    except Exception as exc:
        print(f'Pathfinder goal error: {exc}', flush=True)
        return False


def find_nearby_beds(bot, max_distance):
    if find_beds_js is None:
        return []
    try:
        raw = find_beds_js(bot, float(max_distance))
        data = json.loads(str(raw))
    except Exception as exc:
        print(f'Bed scan error: {exc}', flush=True)
        return []
    if isinstance(data, dict):
        if data.get('error'):
            print(f'Bed scan error: {data["error"]}', flush=True)
        return []
    pos = get_bot_pos(bot)
    beds = []
    seen = set()
    for item in data or []:
        try:
            bx, by, bz = int(item[0]), int(item[1]), int(item[2])
        except Exception:
            continue
        key = (bx, by, bz)
        if key in seen:
            continue
        seen.add(key)
        if pos is None:
            dist = 0.0
        else:
            dist = math.sqrt(
                (bx + 0.5 - pos[0]) ** 2
                + (by + 0.5 - pos[1]) ** 2
                + (bz + 0.5 - pos[2]) ** 2
            )
        beds.append((dist, key))
    beds.sort(key=lambda item: item[0])
    return beds


def bed_ignored(ignored, bed, now):
    for key, expiry in list(ignored.items()):
        if expiry <= now:
            del ignored[key]
    bx, by, bz = bed
    for (ix, iy, iz), expiry in ignored.items():
        if expiry > now and abs(ix - bx) <= 1 and iy == by and abs(iz - bz) <= 1:
            return True
    return False


def call_method_and_wait(owner, method, arg, timeout=4.0):
    if call_async_js is None:
        return 'error', 'JS helper unavailable'
    try:
        call_async_js(owner, method, arg)
    except Exception as exc:
        return 'error', str(exc)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status = str(globalThis.__bradAsyncStatus)
            if status == 'ok':
                return 'ok', ''
            if status == 'error':
                try:
                    error = str(globalThis.__bradAsyncError)
                except Exception:
                    error = ''
                return 'error', error or 'unknown error'
        except Exception:
            pass
        time.sleep(0.05)
    return 'timeout', ''


def run_bot():
    bot = mineflayer.createBot({
        'host': HOST,
        'port': PORT,
        'username': USERNAME,
        'auth': AUTH,
        'profilesFolder': PROFILES_FOLDER,
        'respawn': True,
    })

    spawned = threading.Event()
    disconnected = threading.Event()
    respawned = threading.Event()
    spawn_center = {'x': None, 'z': None}
    spawn_count = {'count': 0}
    path_status = {'status': '', 'time': 0.0}

    if pathfinder is not None:
        try:
            bot.loadPlugin(pathfinder.pathfinder)
        except Exception as exc:
            print(f'Could not load pathfinder plugin: {exc}', flush=True)

    @On(bot, 'spawn')
    def on_spawn(*args):
        pos = get_bot_pos(bot)
        if pos is None:
            return
        x, y, z = pos
        spawn_count['count'] += 1
        if spawn_count['count'] > 1:
            respawned.set()
        spawn_center['x'] = x
        spawn_center['z'] = z
        print(f'Spawned at ({x:.1f}, {y:.1f}, {z:.1f})', flush=True)
        if spawn_count['count'] == 1:
            try:
                bot.chat('I spawned')
            except Exception:
                pass
        spawned.set()

    @On(bot, 'sleep')
    def on_sleep(*args):
        print('Bot is now sleeping', flush=True)

    @On(bot, 'wake')
    def on_wake(*args):
        print('Bot woke up', flush=True)

    @On(bot, 'death')
    def on_death(*args):
        print('Bot died; waiting to respawn', flush=True)

    @On(bot, 'spawnReset')
    def on_spawn_reset(*args):
        print('Spawn point was reset by the game', flush=True)

    @On(bot, 'path_update')
    def on_path_update(*args):
        try:
            results = args[0] if args else None
            status = ''
            if isinstance(results, dict):
                status = results.get('status', '')
            elif results is not None:
                status = getattr(results, 'status', '')
            path_status['status'] = str(status)
            path_status['time'] = time.time()
        except Exception:
            pass

    @On(bot, 'kicked')
    def on_kicked(*args):
        print('Kicked:', *args, flush=True)

    @On(bot, 'error')
    def on_error(*args):
        print('Error:', *args, flush=True)

    @On(bot, 'end')
    def on_end(*args):
        print('Disconnected:', *args, flush=True)
        disconnected.set()

    print(f'Logging in to {HOST}:{PORT} as {USERNAME}...', flush=True)

    try:
        # Wait until the first spawn before doing anything.
        while not disconnected.is_set() and not spawned.wait(timeout=0.5):
            pass
        if disconnected.is_set():
            return

        pathfinder_ready = setup_pathfinder(bot)
        if pathfinder_ready:
            print('Pathfinder ready; using it to walk to beds', flush=True)

        st = {
            'mode': 'SEARCH',
            'bed': None,
            'ignored_beds': {},
            'bed_activated': False,
            'last_activate': 0.0,
            'last_sleep_attempt': 0.0,
            'sleep_retry_delay': 2.0,
            'last_sleep_error': '',
            'last_sleep_error_log': 0.0,
            'last_wait_log': 0.0,
            'sleep_success_logged': False,
            'path_goal_set': False,
            'approach_mode': 'pathfinder' if pathfinder_ready else 'direct',
            'approach_last_progress': 0.0,
            'approach_best_dist': None,
            'direct_started': 0.0,
            'direct_last_pos': None,
            'direct_last_progress': 0.0,
            'direct_best_dist': None,
            'direct_last_gain': 0.0,
            'direct_jumping_until': 0.0,
            'direct_next_jump': 0.0,
            'wander_target': None,
            'wander_time': 0.0,
            'wander_last_pos': None,
            'wander_last_progress': 0.0,
            'wander_jumping_until': 0.0,
            'wander_next_jump': 0.0,
            'last_scan': 0.0,
        }

        def enter_search(now):
            stop_pathfinder(bot)
            stop_movement(bot)
            st['mode'] = 'SEARCH'
            st['bed'] = None
            st['path_goal_set'] = False
            st['wander_target'] = None
            st['wander_last_pos'] = None
            st['wander_jumping_until'] = 0.0
            st['last_scan'] = 0.0

        def enter_approach(bed, now):
            stop_movement(bot)
            stop_pathfinder(bot)
            st['mode'] = 'APPROACH'
            st['bed'] = bed
            st['path_goal_set'] = False
            st['approach_mode'] = 'pathfinder' if pathfinder_ready else 'direct'
            st['approach_last_progress'] = now
            st['approach_best_dist'] = None
            st['direct_started'] = now
            st['direct_last_pos'] = None
            st['direct_last_progress'] = now
            st['direct_best_dist'] = None
            st['direct_last_gain'] = now
            st['direct_jumping_until'] = 0.0
            st['direct_next_jump'] = now + random.uniform(1.0, 3.0)

        def enter_bed(now):
            stop_movement(bot)
            stop_pathfinder(bot)
            st['mode'] = 'BED'
            st['path_goal_set'] = False
            st['bed_activated'] = False
            st['last_activate'] = 0.0
            st['last_sleep_attempt'] = 0.0
            st['sleep_retry_delay'] = 2.0
            st['last_sleep_error'] = ''
            st['last_sleep_error_log'] = 0.0
            st['last_wait_log'] = 0.0
            st['sleep_success_logged'] = False

        while not disconnected.is_set():
            now = time.time()
            if respawned.is_set():
                respawned.clear()
                stop_pathfinder(bot)
                stop_movement(bot)
                if st['mode'] == 'SEARCH':
                    st['wander_target'] = None
                elif st['mode'] == 'APPROACH' and st['bed'] is not None:
                    enter_approach(st['bed'], now)

            pos = get_bot_pos(bot)
            if pos is None:
                time.sleep(LOOP_INTERVAL)
                continue
            px, py, pz = pos
            try:
                sleeping = bool(bot.isSleeping)
            except Exception:
                sleeping = False

            if st['mode'] == 'SEARCH':
                if now - st['last_scan'] >= BED_SCAN_INTERVAL:
                    st['last_scan'] = now
                    for dist, bed in find_nearby_beds(bot, BED_SEARCH_RADIUS):
                        if bed_ignored(st['ignored_beds'], bed, now):
                            continue
                        print(f'Found bed at {bed} ({dist:.1f} blocks away)', flush=True)
                        enter_approach(bed, now)
                        break
                    if st['mode'] != 'SEARCH':
                        continue

                spawn_x = spawn_center['x']
                spawn_z = spawn_center['z']
                if spawn_x is None or spawn_z is None:
                    time.sleep(LOOP_INTERVAL)
                    continue
                if st['wander_target'] is None:
                    st['wander_target'] = choose_target(spawn_x, spawn_z)
                    st['wander_time'] = now
                    st['wander_last_pos'] = None
                    st['wander_last_progress'] = now
                    st['wander_jumping_until'] = 0.0
                    st['wander_next_jump'] = now + random.uniform(1.0, 3.0)

                target_x, target_z = st['wander_target']
                if st['wander_jumping_until'] and now >= st['wander_jumping_until']:
                    try:
                        bot.setControlState('jump', False)
                    except Exception:
                        pass
                    st['wander_jumping_until'] = 0.0

                dist_from_spawn = distance_2d(px, pz, spawn_x, spawn_z)
                if dist_from_spawn > TURN_BACK_DISTANCE:
                    ratio = TURN_BACK_TARGET_RADIUS / dist_from_spawn
                    target_x = spawn_x + (px - spawn_x) * ratio
                    target_z = spawn_z + (pz - spawn_z) * ratio
                    st['wander_target'] = (target_x, target_z)
                    st['wander_time'] = now
                elif (distance_2d(px, pz, target_x, target_z) < ARRIVE_DISTANCE
                      or now - st['wander_time'] > MAX_TARGET_AGE):
                    target_x, target_z = choose_target(spawn_x, spawn_z)
                    st['wander_target'] = (target_x, target_z)
                    st['wander_time'] = now

                dx = target_x - px
                dz = target_z - pz
                yaw = math.atan2(-dx, dz)
                try:
                    bot.look(yaw, 0, True)
                    bot.setControlState('forward', True)
                except Exception:
                    pass

                if st['wander_last_pos'] is None:
                    st['wander_last_pos'] = (px, pz)
                    st['wander_last_progress'] = now
                elif distance_2d(px, pz, *st['wander_last_pos']) > 0.75:
                    st['wander_last_pos'] = (px, pz)
                    st['wander_last_progress'] = now
                elif now - st['wander_last_progress'] > 2.0:
                    try:
                        bot.setControlState('jump', True)
                    except Exception:
                        pass
                    st['wander_jumping_until'] = now + 0.25
                    target_x, target_z = choose_target(spawn_x, spawn_z)
                    st['wander_target'] = (target_x, target_z)
                    st['wander_time'] = now
                    st['wander_last_pos'] = (px, pz)
                    st['wander_last_progress'] = now

                if now >= st['wander_next_jump']:
                    try:
                        on_ground = bool(bot.entity.onGround)
                    except Exception:
                        on_ground = False
                    if on_ground and not st['wander_jumping_until']:
                        try:
                            bot.setControlState('jump', True)
                        except Exception:
                            pass
                        st['wander_jumping_until'] = now + 0.2
                    st['wander_next_jump'] = now + random.uniform(2.0, 5.0)

                time.sleep(LOOP_INTERVAL)
                continue

            elif st['mode'] == 'APPROACH':
                bed = st['bed']
                if bed is None:
                    enter_search(now)
                    continue
                bx, by, bz = bed
                block = get_block_at(bot, bx, by, bz)
                if not is_bed_block(block):
                    print(f'Bed at {bed} is gone; searching again', flush=True)
                    enter_search(now)
                    continue

                horiz = distance_2d(px, pz, bx + 0.5, bz + 0.5)
                if horiz <= BED_NEAR_XZ and abs(py - by) <= BED_NEAR_Y:
                    print(f'Reached bed at {bed} (dist={horiz:.1f}); using it now', flush=True)
                    enter_bed(now)
                    continue

                if st['approach_mode'] == 'pathfinder':
                    if not st['path_goal_set']:
                        path_status['status'] = ''
                        path_status['time'] = now
                        if set_bed_goal(bot, bed):
                            st['path_goal_set'] = True
                            st['approach_best_dist'] = horiz
                            st['approach_last_progress'] = now
                        else:
                            st['approach_mode'] = 'direct'
                    if st['approach_mode'] == 'pathfinder':
                        if st['approach_best_dist'] is None or horiz < st['approach_best_dist'] - 0.5:
                            st['approach_best_dist'] = horiz
                            st['approach_last_progress'] = now
                        stuck_for = now - st['approach_last_progress']
                        status = path_status['status']
                        no_path = (status in ('noPath', 'timeout')
                                   and now - path_status['time'] > 0.8)
                        if no_path or stuck_for > PATHFINDER_STUCK_TIME:
                            print(
                                f'Pathfinder stalled toward {bed} (status={status}, '
                                f'stuck={stuck_for:.1f}s); trying direct walk',
                                flush=True,
                            )
                            stop_pathfinder(bot)
                            stop_movement(bot)
                            st['approach_mode'] = 'direct'
                            st['path_goal_set'] = False
                            st['direct_started'] = now
                            st['direct_last_pos'] = None
                            st['direct_last_progress'] = now
                            st['direct_best_dist'] = None
                            st['direct_last_gain'] = now
                            st['direct_jumping_until'] = 0.0
                            st['direct_next_jump'] = now + random.uniform(1.0, 3.0)
                        else:
                            time.sleep(LOOP_INTERVAL)
                            continue

                if st['approach_mode'] == 'direct':
                    if now - st['direct_started'] > DIRECT_APPROACH_TIMEOUT:
                        print(f'Could not reach bed {bed}; ignoring it for now', flush=True)
                        st['ignored_beds'][bed] = now + BED_IGNORE_SECONDS
                        enter_search(now)
                        continue
                    if (st['direct_best_dist'] is None
                            or horiz < st['direct_best_dist'] - 0.75):
                        st['direct_best_dist'] = horiz
                        st['direct_last_gain'] = now
                    elif now - st['direct_last_gain'] > DIRECT_STUCK_GIVEUP:
                        print(f'Stuck while walking to bed {bed}; ignoring it for now', flush=True)
                        st['ignored_beds'][bed] = now + BED_IGNORE_SECONDS
                        enter_search(now)
                        continue

                    if st['direct_jumping_until'] and now >= st['direct_jumping_until']:
                        try:
                            bot.setControlState('jump', False)
                        except Exception:
                            pass
                        st['direct_jumping_until'] = 0.0

                    dx = (bx + 0.5) - px
                    dz = (bz + 0.5) - pz
                    yaw = math.atan2(-dx, dz)
                    try:
                        bot.look(yaw, 0, True)
                        bot.setControlState('forward', True)
                    except Exception:
                        pass

                    if st['direct_last_pos'] is None:
                        st['direct_last_pos'] = (px, pz)
                        st['direct_last_progress'] = now
                    elif distance_2d(px, pz, *st['direct_last_pos']) > 0.75:
                        st['direct_last_pos'] = (px, pz)
                        st['direct_last_progress'] = now
                    elif now - st['direct_last_progress'] > 2.0:
                        try:
                            bot.setControlState('jump', True)
                        except Exception:
                            pass
                        st['direct_jumping_until'] = now + 0.25
                        st['direct_last_pos'] = (px, pz)
                        st['direct_last_progress'] = now

                    if now >= st['direct_next_jump']:
                        try:
                            on_ground = bool(bot.entity.onGround)
                        except Exception:
                            on_ground = False
                        if on_ground and not st['direct_jumping_until']:
                            try:
                                bot.setControlState('jump', True)
                            except Exception:
                                pass
                            st['direct_jumping_until'] = now + 0.2
                        st['direct_next_jump'] = now + random.uniform(1.5, 3.0)

                    time.sleep(LOOP_INTERVAL)
                    continue

            elif st['mode'] == 'BED':
                bed = st['bed']
                if bed is None:
                    enter_search(now)
                    continue
                bx, by, bz = bed
                block = get_block_at(bot, bx, by, bz)
                if not is_bed_block(block):
                    print(f'Bed at {bed} disappeared; searching again', flush=True)
                    enter_search(now)
                    continue

                if sleeping:
                    if not st['sleep_success_logged']:
                        t, day, storm = get_time_info(bot)
                        sp = get_spawn_point(bot)
                        print(
                            f'SUCCESS: sleeping in bed at {bed} (timeOfDay={t}, '
                            f'day={day}, storm={storm}, spawnPoint={sp})',
                            flush=True,
                        )
                        st['sleep_success_logged'] = True
                    time.sleep(0.5)
                    continue

                if st['sleep_success_logged']:
                    print('Woke up; staying beside the bed for the next sleep', flush=True)
                    st['sleep_success_logged'] = False

                horiz = distance_2d(px, pz, bx + 0.5, bz + 0.5)
                if horiz > BED_LEAVE_DISTANCE or abs(py - by) > 3.0:
                    print(f'Moved away from bed at {bed} (dist={horiz:.1f}); walking back', flush=True)
                    enter_approach(bed, now)
                    continue

                # Right-clicking the bed sets the spawn point even during daytime.
                if (not st['bed_activated']
                        or now - st['last_activate'] >= BED_ACTIVATE_RETRY):
                    status, error = call_method_and_wait(
                        bot, 'activateBlock', block, timeout=2.0
                    )
                    st['last_activate'] = time.time()
                    if status == 'ok':
                        if not st['bed_activated']:
                            print(f'Right-clicked bed at {bed} to set it as spawn point', flush=True)
                        st['bed_activated'] = True
                    else:
                        print(f'Bed activation failed ({status}): {error}', flush=True)
                    try:
                        if bool(bot.isSleeping):
                            continue
                    except Exception:
                        pass

                t, day, storm = get_time_info(bot)
                night = storm or (NIGHT_START <= t <= NIGHT_END)
                if not night:
                    if now - st['last_wait_log'] >= 10.0:
                        sp = get_spawn_point(bot)
                        print(
                            f'Waiting for night to sleep at {bed}: timeOfDay={t} '
                            f'day={day} storm={storm} spawnPoint={sp}',
                            flush=True,
                        )
                        st['last_wait_log'] = now
                    time.sleep(LOOP_INTERVAL)
                    continue

                if now - st['last_sleep_attempt'] >= st['sleep_retry_delay']:
                    print(
                        f'Night/storm active (timeOfDay={t}, storm={storm}); '
                        f'trying to sleep at {bed}',
                        flush=True,
                    )
                    status, error = call_method_and_wait(
                        bot, 'sleep', block, timeout=4.0
                    )
                    st['last_sleep_attempt'] = time.time()
                    try:
                        sleeping_now = bool(bot.isSleeping)
                    except Exception:
                        sleeping_now = False
                    if (status == 'ok' or sleeping_now
                            or (status == 'error' and 'already sleeping' in error.lower())):
                        st['sleep_retry_delay'] = 2.0
                        if not st['sleep_success_logged']:
                            t2, day2, storm2 = get_time_info(bot)
                            sp = get_spawn_point(bot)
                            print(
                                f'SUCCESS: sleeping in bed at {bed} (timeOfDay={t2}, '
                                f'day={day2}, storm={storm2}, spawnPoint={sp})',
                                flush=True,
                            )
                            st['sleep_success_logged'] = True
                    elif status == 'error':
                        low = error.lower()
                        now2 = time.time()
                        if (low != st['last_sleep_error']
                                or now2 - st['last_sleep_error_log'] >= 10.0):
                            print(f'Sleep attempt failed: {error}', flush=True)
                            st['last_sleep_error'] = low
                            st['last_sleep_error_log'] = now2
                        if 'too far' in low or 'cant click' in low:
                            print(f'Repositioning toward bed at {bed}', flush=True)
                            enter_approach(bed, now2)
                            continue
                        if ('half bed' in low or 'not a bed' in low
                                or 'wrong block' in low):
                            print(f'Bed at {bed} is invalid; searching again', flush=True)
                            st['ignored_beds'][bed] = now2 + BED_IGNORE_SECONDS
                            enter_search(now2)
                            continue
                        if 'monsters' in low or 'occupied' in low:
                            st['sleep_retry_delay'] = 3.0
                        elif 'not night' in low or 'thunderstorm' in low:
                            st['sleep_retry_delay'] = 1.0
                        else:
                            st['sleep_retry_delay'] = 2.0
                    elif status == 'timeout':
                        print('Sleep request timed out; retrying', flush=True)
                        st['sleep_retry_delay'] = 2.0

                time.sleep(LOOP_INTERVAL)
                continue
    finally:
        stop_pathfinder(bot)
        stop_movement(bot)
        try:
            bot.quit()
        except Exception:
            pass


def main():
    while True:
        try:
            run_bot()
        except Exception as exc:
            print('Bot session error:', exc, flush=True)
        print('Reconnecting in 5 seconds...', flush=True)
        time.sleep(5)


if __name__ == '__main__':
    main()
