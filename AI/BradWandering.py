import math
import random
import threading
import time

from javascript import require, On, Once, AsyncTask, once, off

mineflayer = require('mineflayer')

HOST = 'localhost'
PORT = 25565
USERNAME = 'dunhambrad7@gmail.com'
AUTH = 'microsoft'
PROFILES_FOLDER = './auth-cache'   # tokens are cached here

# Wandering settings
WANDER_RADIUS = 85.0            # pick random targets up to this far from spawn
TURN_BACK_DISTANCE = 92.0       # steer back once this far from spawn
TURN_BACK_TARGET_RADIUS = 45.0  # when turning back, aim for this radius
MIN_TARGET_DISTANCE = 8.0       # avoid tiny targets right next to spawn
ARRIVE_DISTANCE = 2.5           # consider a target reached within this distance
MAX_TARGET_AGE = 25.0           # pick a new target if one takes too long
LOOP_INTERVAL = 0.2


def distance_2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def choose_target(spawn_x, spawn_z):
    angle = random.uniform(0, 2 * math.pi)
    radius = random.uniform(MIN_TARGET_DISTANCE, WANDER_RADIUS)
    return (
        spawn_x + math.cos(angle) * radius,
        spawn_z + math.sin(angle) * radius,
    )


def run_bot():
    bot = mineflayer.createBot({
        'host': HOST,
        'port': PORT,
        'username': USERNAME,
        'auth': AUTH,
        'profilesFolder': PROFILES_FOLDER,
    })

    spawned = threading.Event()
    disconnected = threading.Event()
    spawn_center = {'x': None, 'z': None}

    @On(bot, 'spawn')
    def on_spawn(*args):
        pos = bot.entity.position
        if pos is None:
            return
        x, z = float(pos.x), float(pos.z)
        if spawn_center['x'] is None:
            spawn_center['x'] = x
            spawn_center['z'] = z
            print(f'Spawned at ({x:.1f}, {z:.1f})', flush=True)
            try:
                bot.chat('I spawned')
            except Exception:
                pass
        spawned.set()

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

        while not disconnected.is_set():
            spawn_x = spawn_center['x']
            spawn_z = spawn_center['z']
            target_x, target_z = choose_target(spawn_x, spawn_z)
            target_time = time.time()

            last_pos = None
            last_progress_time = time.time()
            jumping_until = 0.0
            next_jump_time = time.time() + random.uniform(1.0, 3.0)

            while not disconnected.is_set():
                now = time.time()

                pos = bot.entity.position
                if pos is None:
                    time.sleep(LOOP_INTERVAL)
                    continue

                x, y, z = float(pos.x), float(pos.y), float(pos.z)
                on_ground = bool(bot.entity.onGround)

                # Release a jump after a short press.
                if jumping_until and now >= jumping_until:
                    bot.setControlState('jump', False)
                    jumping_until = 0.0

                # Stay within ~100 blocks of spawn: turn back if drifting out.
                dist_from_spawn = distance_2d(x, z, spawn_x, spawn_z)
                if dist_from_spawn > TURN_BACK_DISTANCE:
                    ratio = TURN_BACK_TARGET_RADIUS / dist_from_spawn
                    target_x = spawn_x + (x - spawn_x) * ratio
                    target_z = spawn_z + (z - spawn_z) * ratio
                    target_time = now

                # Pick a new random target when the current one is reached or stale.
                elif (distance_2d(x, z, target_x, target_z) < ARRIVE_DISTANCE
                      or now - target_time > MAX_TARGET_AGE):
                    target_x, target_z = choose_target(spawn_x, spawn_z)
                    target_time = now

                # Face the target and walk forward.
                dx = target_x - x
                dz = target_z - z
                yaw = math.atan2(-dx, dz)
                bot.look(yaw, 0, True)
                bot.setControlState('forward', True)

                # Make slow progress checks and hop over obstacles if stuck.
                if last_pos is None:
                    last_pos = (x, z)
                    last_progress_time = now
                elif distance_2d(x, z, last_pos[0], last_pos[1]) > 0.75:
                    last_pos = (x, z)
                    last_progress_time = now
                elif now - last_progress_time > 2.0:
                    bot.setControlState('jump', True)
                    jumping_until = now + 0.25
                    target_x, target_z = choose_target(spawn_x, spawn_z)
                    target_time = now
                    last_pos = (x, z)
                    last_progress_time = now

                # Occasionally hop while walking (helps with small terrain bumps).
                if now >= next_jump_time:
                    if on_ground and not jumping_until:
                        bot.setControlState('jump', True)
                        jumping_until = now + 0.2
                    next_jump_time = now + random.uniform(2.0, 5.0)

                time.sleep(LOOP_INTERVAL)
    finally:
        for state in ('forward', 'jump', 'sprint'):
            try:
                bot.setControlState(state, False)
            except Exception:
                pass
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
