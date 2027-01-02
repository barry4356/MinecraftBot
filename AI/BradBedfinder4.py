import json
import math
import random
import re
import threading
import time

from javascript import require, On, Once, AsyncTask, once, off, globalThis

mineflayer = require('mineflayer')
Vec3 = require('vec3').Vec3

try:
    pathfinder = require('mineflayer-pathfinder')
    Movements = pathfinder.Movements
    GoalFollow = pathfinder.goals.GoalFollow
    GoalNear = pathfinder.goals.GoalNear
    PATHFINDER_IMPORT_ERROR = None
except Exception as _pf_exc:
    pathfinder = None
    Movements = None
    GoalFollow = None
    GoalNear = None
    PATHFINDER_IMPORT_ERROR = str(_pf_exc)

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

# Varying pop song lyric replies when someone addresses the bot in chat.
POP_LYRIC_REPLIES = (
    "Don't go chasing waterfalls, please stick to the rivers and the lakes that you're used to.",
    "Never gonna give you up, never gonna let you down.",
    "Hey, I just met you, and this is crazy, but here's my number, so call me, maybe.",
    "Is it too late now to say sorry?",
    "Cause the players gonna play, play, play, play, play, and the haters gonna hate, hate, hate, hate, hate.",
    "Oops!... I did it again, I played with your heart, got lost in the game.",
    "Tell me why, ain't nothing but a heartache.",
    "Oh, I wanna dance with somebody, I wanna feel the heat with somebody.",
    "If you wanna be my lover, you gotta get with my friends.",
    "Oh, girls just wanna have fun!",
    "You can dance, you can jive, having the time of your life.",
    "You can stand under my umbrella, ella, ella, eh, eh, eh.",
    "Cause baby, you're a firework, come on, show 'em what you're worth.",
    "Don't believe me, just watch!",
    "All the single ladies, now put your hands up!",
    "Can't read my, can't read my, no he can't read my poker face.",
    "Ooh, I'm blinded by the lights!",
    "Did a full 180, crazy, thinking 'bout the way I was.",
    "Billie Jean is not my lover.",
    "Because I'm happy! Clap along if you feel like a room without a roof.",
    "Don't stop me now, I'm having such a good time, I'm having a ball!",
    "Somebody once told me the world is gonna roll me, I ain't the sharpest tool in the shed.",
    "Take on me, take me on, I'll be gone in a day or two.",
    "We're up all night to get lucky.",
)
BOT_CHAT_ALIASES = (
    'brad', 'bradbedfinder', 'bradbedfinder4', 'bedfinder', 'bedfinder4',
    'bradironminor', 'bradironminorv1', 'ironminor', 'miner',
    'bradlumberjack', 'bradlumberjackv1', 'lumberjack',
    'bradwandering', 'wandering', 'bot',
)

BED_CONFIRM_PATTERN = re.compile(
    r'(respawn\s*point\s*set|spawn\s*point\s*set|'
    r'spawn\s*point.{0,20}\bset\b|\bset\b.{0,20}spawn\s*point)',
    re.IGNORECASE,
)

FIND_BEDS_JS = globalThis.eval("""(function (bot, maxDistance, count) {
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
      out.push({
        x: Math.floor(p.x),
        y: Math.floor(p.y),
        z: Math.floor(p.z),
        name: b ? String(b.name) : null
      });
    }
    return JSON.stringify(out);
  } catch (err) {
    return JSON.stringify({ error: String(err && err.message ? err.message : err) });
  }
})""")


AUGMENT_MOVEMENTS_JS = globalThis.eval("""(function (bot, movements) {
  try {
    var reg = bot.registry;
    var avoidNames = ['water','lava','bubble_column','kelp','kelp_plant','seagrass','tall_seagrass',
      'fire','soul_fire','cobweb','web','sweet_berry_bush','powder_snow','cactus','magma_block',
      'wither_rose','campfire','soul_campfire','lava_cauldron'];
    for (var i = 0; i < avoidNames.length; i++) {
      var b = reg.blocksByName[avoidNames[i]];
      if (b) {
        movements.blocksToAvoid.add(b.id);
        movements.blocksCantBreak.add(b.id);
        if (movements.replaceables) movements.replaceables.delete(b.id);
      }
    }

    function isWoodDoorName(name) {
      if (!name) return false;
      var n = String(name);
      if (n.indexOf('iron') >= 0 || n.indexOf('trapdoor') >= 0) return false;
      return /(^|_)door$/.test(n);
    }
    function doorProps(block) {
      try {
        if (typeof block.getProperties === 'function') return block.getProperties() || {};
        return block._properties || {};
      } catch (e) { return {}; }
    }
    function isDoorOpen(block) {
      var p = doorProps(block);
      var v = p.open;
      return v === true || v === 'true' || v === 1;
    }
    function isDoorUpper(block) {
      var p = doorProps(block);
      var v = p.half;
      if (v !== undefined && v !== null) {
        var s = String(v).toLowerCase();
        return s === 'upper' || s === 'top' || s === '1';
      }
      if (block.metadata !== undefined && block.metadata !== null) {
        return (Number(block.metadata) & 8) !== 0;
      }
      return false;
    }

    // Only wooden doors are openable; fence gates are avoided instead.
    movements.openable.clear();
    var doorIds = new Set();
    for (var j = 0; j < reg.blocksArray.length; j++) {
      var blk = reg.blocksArray[j];
      var n = String(blk.name || '');
      if (n.includes('gate')) {
        movements.blocksToAvoid.add(blk.id);
        movements.blocksCantBreak.add(blk.id);
      }
      if (isWoodDoorName(n)) {
        movements.openable.add(blk.id);
        doorIds.add(blk.id);
      }
    }
    var doorCount = doorIds.size;
    movements.canOpenDoors = true;
    if (movements.scafoldingBlocks) movements.scafoldingBlocks = [];

    // Open doors are physically passable, but their block state still has
    // boundingBox 'block'. Expose open doors as empty so pathfinder routes
    // through open doorways instead of treating them as walls.
    var origBlockAt = bot.__bradBedfinderOrigBlockAt || bot.blockAt.bind(bot);
    if (!bot.__bradBedfinderBlockAtPatched) {
      bot.__bradBedfinderOrigBlockAt = origBlockAt;
      bot.blockAt = function (pos, useExtraInfo) {
        var b = origBlockAt(pos, useExtraInfo);
        if (b && doorIds.has(b.type) && isDoorOpen(b)) {
          b.shapes = [];
          b.boundingBox = 'empty';
        }
        return b;
      };
      bot.__bradBedfinderBlockAtPatched = true;
    }

    // Correct door safe/physical flags per half: closed lower half is the
    // interactable trigger, upper half never blocks head space, open doors
    // are fully passable.
    var origGetBlock = movements.getBlock.bind(movements);
    movements.getBlock = function (pos, dx, dy, dz) {
      var block = origGetBlock(pos, dx, dy, dz);
      if (block && doorIds.has(block.type)) {
        var open = isDoorOpen(block);
        var noShapes = block.shapes && block.shapes.length === 0;
        if (open || noShapes) {
          block.safe = true;
          block.physical = false;
        } else if (isDoorUpper(block)) {
          block.safe = true;
          block.physical = false;
        } else {
          block.safe = false;
          block.physical = true;
        }
      }
      return block;
    };

    // useOne interactions should not consume scaffolding budget.
    var origMoveForward = movements.getMoveForward;
    movements.getMoveForward = function (node, dir, neighbors) {
      var before = neighbors.length;
      origMoveForward.call(this, node, dir, neighbors);
      for (var k = before; k < neighbors.length; k++) {
        var mv = neighbors[k];
        if (mv && mv.toPlace && mv.toPlace.length > 0) {
          var onlyUse = true;
          for (var q = 0; q < mv.toPlace.length; q++) {
            if (!mv.toPlace[q] || !mv.toPlace[q].useOne) { onlyUse = false; break; }
          }
          if (onlyUse) mv.remainingBlocks = node.remainingBlocks;
        }
      }
    };

    // Wait for the server to change the door state after interacting so
    // pathfinder never re-plans against a stale closed door and toggles it back.
    if (!bot.__bradBedfinderDoorPatched) {
      var origActivate = bot.activateBlock.bind(bot);
      bot.activateBlock = async function (block, direction, cursorPos) {
        if (!block || !doorIds.has(block.type)) {
          return await origActivate(block, direction, cursorPos);
        }
        var before = isDoorOpen(block);
        await origActivate(block, direction, cursorPos);
        var start = Date.now();
        while (Date.now() - start < 1500) {
          var cur = null;
          try { cur = origBlockAt(block.position); } catch (e) {}
          if (cur && doorIds.has(cur.type) && isDoorOpen(cur) !== before) return;
          await new Promise(function (resolve) { setTimeout(resolve, 35); });
        }
      };
      bot.__bradBedfinderDoorPatched = true;
    }

    return JSON.stringify({
      ok: true,
      avoidCount: movements.blocksToAvoid.size,
      doorCount: doorCount,
      openableCount: movements.openable.size,
      canOpenDoors: movements.canOpenDoors
    });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")


def distance_2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def distance_3d(ax, ay, az, bx, by, bz):
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2)


def choose_target(spawn_x, spawn_z):
    angle = random.uniform(0, 2 * math.pi)
    radius = random.uniform(MIN_TARGET_DISTANCE, WANDER_RADIUS)
    return (
        spawn_x + math.cos(angle) * radius,
        spawn_z + math.sin(angle) * radius,
    )


def stop_controls(bot):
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
        print(f'[pathfinder] unavailable: {PATHFINDER_IMPORT_ERROR}', flush=True)
        return False
    try:
        movements = Movements(bot)
        movements.canDig = False
        movements.allow1by1towers = False
        movements.allowParkour = False
        movements.allowFreeMotion = False
        movements.allowSprinting = True
        movements.canOpenDoors = True
        try:
            movements.maxDropDown = 3
        except Exception:
            pass
        try:
            movements.liquidCost = 1000
        except Exception:
            pass
        try:
            movements.allowEntityDetection = False
        except Exception:
            pass
        augment = {}
        try:
            augment = json.loads(str(AUGMENT_MOVEMENTS_JS(bot, movements)))
        except Exception as exc:
            augment = {'ok': False, 'error': str(exc)}
        bot.pathfinder.setMovements(movements)
        try:
            bot.pathfinder.thinkTimeout = 5000
            bot.pathfinder.tickTimeout = 40
        except Exception:
            pass
        if not augment.get('ok'):
            print(
                f'[pathfinder] movement/door patch error: {augment.get("error")}',
                flush=True,
            )
        print(
            '[pathfinder] ready (canDig=False towers=False parkour=False '
            'canOpenDoors=True maxDropDown=3, '
            f'doors={augment.get("doorCount")} '
            f'openable={augment.get("openableCount")} '
            f'augment_ok={augment.get("ok")})',
            flush=True,
        )
        return True
    except Exception as exc:
        print(f'[pathfinder] setup failed: {exc}', flush=True)
        return False


def has_pathfinder(bot):
    if pathfinder is None or GoalFollow is None:
        return False
    try:
        return bot.pathfinder is not None
    except Exception:
        return False


def bot_chat(bot, text):
    text = str(text).replace('\n', ' ').strip()
    if not text:
        return
    chunks = []
    while len(text) > 220:
        cut = text.rfind(' ', 0, 220)
        if cut < 80:
            cut = 220
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    for chunk in chunks:
        try:
            bot.chat(chunk)
            print(f'[chat] -> {chunk}', flush=True)
        except Exception as exc:
            print(f'[chat] FAILED to send {chunk!r}: {exc}', flush=True)


def bot_chat_names(bot):
    names = []

    def add(value):
        if not value:
            return
        name = str(value).strip()
        if name and all(name.lower() != existing.lower() for existing in names):
            names.append(name)

    try:
        add(getattr(bot, 'username', ''))
    except Exception:
        pass
    if USERNAME:
        add(USERNAME)
        if '@' in USERNAME:
            add(USERNAME.split('@', 1)[0])
    for alias in BOT_CHAT_ALIASES:
        add(alias)
    return names


def message_addresses_bot(message, names):
    low = str(message or '').lower()
    if not low:
        return False
    for name in names:
        token = str(name or '').lower()
        if not token:
            continue
        pattern = r'(?<![a-z0-9_])' + re.escape(token) + r'(?![a-z0-9_])'
        if re.search(pattern, low):
            return True
    return False


def message_has_word(message, word):
    low = str(message or '').lower()
    return bool(re.search(
        r'(?<![a-z0-9_])' + re.escape(word) + r'(?![a-z0-9_])', low
    ))


def pick_pop_lyric(state):
    recent = state.setdefault('recent_chat_replies', [])
    recent_set = set(recent[-8:])
    pool = [reply for reply in POP_LYRIC_REPLIES if reply not in recent_set]
    if not pool:
        pool = list(POP_LYRIC_REPLIES)
    reply = random.choice(pool)
    recent.append(reply)
    state['recent_chat_replies'] = recent[-8:]
    return reply


def handle_chat(bot, state, username, message, whisper=False):
    sender = str(username or '').strip()
    text = str(message or '').strip()
    if not text:
        return False
    names = bot_chat_names(bot)
    if sender and any(sender.lower() == name.lower() for name in names):
        return False
    if not whisper and not message_addresses_bot(text, names):
        return False

    if message_has_word(text, 'follow'):
        if not sender:
            return False
        state['mode'] = 'follow'
        state['follow_target'] = sender
        state['follow_seq'] = int(state.get('follow_seq', 0)) + 1
        print(
            f'[chat] {sender!r} asked to follow (whisper={whisper}): {text[:160]!r}',
            flush=True,
        )
        bot_chat(bot, f"Okay {sender}, I'm following you now!")
        return True

    if message_has_word(text, 'stay'):
        state['mode'] = 'stay'
        state['follow_target'] = None
        state['stay_seq'] = int(state.get('stay_seq', 0)) + 1
        print(
            f'[chat] {sender or "?"!r} asked to stay/claim bed '
            f'(whisper={whisper}): {text[:160]!r}',
            flush=True,
        )
        return True

    reply = pick_pop_lyric(state)
    print(
        f'[chat] addressed by {sender or "?"}{" (whisper)" if whisper else ""}: '
        f'{text[:160]!r} -> pop lyric reply {reply!r}',
        flush=True,
    )
    bot_chat(bot, reply)
    return True


def is_passable_name(name):
    if not name:
        return False
    low = str(name).lower()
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


def block_at(bot, x, y, z):
    try:
        return bot.blockAt(Vec3(int(x), int(y), int(z)))
    except Exception:
        return None


def find_beds(bot):
    for max_distance in (32.0, 64.0):
        try:
            result = json.loads(str(FIND_BEDS_JS(bot, max_distance, 2000)))
        except Exception as exc:
            print(f'[bed] findBlocks error: {exc}', flush=True)
            continue
        if isinstance(result, dict):
            print(f'[bed] findBlocks returned error: {result.get("error")}', flush=True)
            continue
        if result:
            return result
    return []


def find_bed_stand_points(bot, group):
    points = []
    seen = set()
    pos = bot.entity.position
    px, py, pz = float(pos.x), float(pos.y), float(pos.z)
    for c in group:
        bx, by, bz = c['x'], c['y'], c['z']
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            sx, sy, sz = bx + dx, by, bz + dz
            here = block_at(bot, sx, sy, sz)
            above = block_at(bot, sx, sy + 1, sz)
            below = block_at(bot, sx, sy - 1, sz)
            if here is None or above is None or below is None:
                continue
            try:
                here_name = str(here.name)
                above_name = str(above.name)
                below_name = str(below.name)
            except Exception:
                continue
            if (is_passable_name(here_name) and is_passable_name(above_name)
                    and not is_passable_name(below_name)):
                key = (sx, sy, sz)
                if key in seen:
                    continue
                seen.add(key)
                points.append((
                    distance_3d(px, py, pz, sx + 0.5, float(sy), sz + 0.5),
                    (sx + 0.5, float(sy), sz + 0.5),
                ))
    points.sort(key=lambda item: item[0])
    return points


def walk_to_bed_point(bot, state, target_x, target_z, tolerance=0.45, timeout=25.0):
    start = time.time()
    last_pos = None
    last_progress = start
    jumping_until = 0.0
    best = None
    try:
        while time.time() - start < timeout:
            if state.get('mode') != 'stay':
                return False
            pos = bot.entity.position
            if pos is None:
                time.sleep(0.1)
                continue
            x, y, z = float(pos.x), float(pos.y), float(pos.z)
            d = distance_2d(x, z, target_x, target_z)
            if d <= tolerance:
                stop_controls(bot)
                print(f'[bed] reached bedside ({target_x:.1f}, {y:.1f}, {target_z:.1f}) d={d:.2f}', flush=True)
                return True
            now = time.time()
            if jumping_until and now >= jumping_until:
                try:
                    bot.setControlState('jump', False)
                except Exception:
                    pass
                jumping_until = 0.0
            dx = target_x - x
            dz = target_z - z
            try:
                bot.look(math.atan2(-dx, dz), 0, True)
            except Exception:
                pass
            bot.setControlState('forward', True)
            if last_pos is None or distance_2d(x, z, last_pos[0], last_pos[1]) > 0.4:
                last_pos = (x, z)
                last_progress = now
            elif now - last_progress > 1.2 and not jumping_until:
                try:
                    bot.setControlState('jump', True)
                except Exception:
                    pass
                jumping_until = now + 0.25
                last_pos = (x, z)
            if best is None or d < best - 0.1:
                best = d
                last_progress = now
            if now - last_progress > 8.0:
                print(f'[bed] stuck walking to bed at ({x:.1f}, {y:.1f}, {z:.1f}) d={d:.1f}', flush=True)
                break
            time.sleep(0.08)
    finally:
        stop_controls(bot)
    return False


def nearest_bed_reach_distance(bot, group):
    """Shortest eye-to-bed-block distance in the bed group."""
    pos = bot.entity.position
    if pos is None:
        return None
    eye_x = float(pos.x)
    eye_y = float(pos.y) + 1.62
    eye_z = float(pos.z)
    best = None
    for c in group:
        d = distance_3d(
            eye_x, eye_y, eye_z,
            c['x'] + 0.5, c['y'] + 0.5, c['z'] + 0.5,
        )
        if best is None or d < best:
            best = d
    return best


def navigate_to_bed_point(bot, state, target_x, target_y, target_z,
                          goal_range=0.6, timeout=18.0):
    """Walk to a bedside point, preferring pathfinder (with door support)."""
    if not (bool(pathfinder) and has_pathfinder(bot) and GoalNear is not None):
        return walk_to_bed_point(
            bot, state, target_x, target_z,
            tolerance=max(0.45, goal_range), timeout=timeout,
        )

    stop_controls(bot)
    state['path_status'] = ''
    state['path_status_time'] = time.time()
    try:
        bot.pathfinder.setGoal(None)
        goal = GoalNear(float(target_x), float(target_y), float(target_z),
                        float(goal_range))
        bot.pathfinder.setGoal(goal)
    except Exception as exc:
        print(f'[bed] pathfinder goal error: {exc}', flush=True)
        return walk_to_bed_point(
            bot, state, target_x, target_z,
            tolerance=max(0.45, goal_range), timeout=timeout,
        )

    start = time.time()
    last_pos = None
    last_progress = start
    reached = False
    try:
        while time.time() - start < timeout:
            if state.get('mode') != 'stay':
                return False
            pos = bot.entity.position
            if pos is None:
                time.sleep(0.1)
                continue
            x, y, z = float(pos.x), float(pos.y), float(pos.z)
            d3 = distance_3d(x, y, z, target_x, target_y, target_z)
            d2 = distance_2d(x, z, target_x, target_z)
            if d3 <= goal_range + 0.55 or (d3 <= 1.5 and d2 <= goal_range):
                stop_controls(bot)
                print(
                    f'[bed] pathfinder reached bedside '
                    f'({target_x:.1f},{target_y:.1f},{target_z:.1f}) '
                    f'd2={d2:.2f} d3={d3:.2f}',
                    flush=True,
                )
                reached = True
                return True
            now = time.time()
            if last_pos is None or distance_3d(
                x, y, z, last_pos[0], last_pos[1], last_pos[2]
            ) > 0.5:
                last_pos = (x, y, z)
                last_progress = now
            status = str(state.get('path_status') or '')
            status_age = now - float(state.get('path_status_time', 0.0))
            if status in ('noPath', 'timeout') and status_age > 0.7:
                print(
                    f'[bed] pathfinder {status} walking to '
                    f'({target_x:.1f},{target_y:.1f},{target_z:.1f}) '
                    f'from ({x:.1f},{y:.1f},{z:.1f}) d={d3:.1f}',
                    flush=True,
                )
                break
            if now - last_progress > 7.0:
                print(
                    f'[bed] pathfinder stuck walking to bed at '
                    f'({x:.1f},{y:.1f},{z:.1f}) d={d3:.1f}',
                    flush=True,
                )
                break
            time.sleep(0.1)
    finally:
        stop_pathfinder(bot)
        stop_controls(bot)
    if not reached:
        print(
            f'[bed] pathfinder did not reach bedside '
            f'({target_x:.1f},{target_y:.1f},{target_z:.1f})',
            flush=True,
        )
    return reached


def claim_nearest_bed(bot, state):
    stop_controls(bot)
    stop_pathfinder(bot)
    state['claimed_bed'] = None
    beds = find_beds(bot)
    if not beds:
        print('[bed] no beds found nearby', flush=True)
        return False

    pos = bot.entity.position
    px, py, pz = float(pos.x), float(pos.y), float(pos.z)
    candidates = []
    for entry in beds:
        try:
            x = int(entry['x'])
            y = int(entry['y'])
            z = int(entry['z'])
            candidates.append({
                'x': x, 'y': y, 'z': z,
                'name': entry.get('name'),
                'd': distance_3d(px, py, pz, x + 0.5, y + 0.5, z + 0.5),
            })
        except Exception:
            continue
    if not candidates:
        print('[bed] no usable bed candidates', flush=True)
        return False
    candidates.sort(key=lambda c: c['d'])
    nearest = candidates[0]
    group = [c for c in candidates if math.sqrt(
        (c['x'] - nearest['x']) ** 2
        + (c['y'] - nearest['y']) ** 2
        + (c['z'] - nearest['z']) ** 2
    ) <= 1.5]
    print(
        f'[bed] nearest bed: {nearest["name"]} at '
        f'({nearest["x"]},{nearest["y"]},{nearest["z"]}) d={nearest["d"]:.2f}',
        flush=True,
    )

    stand_points = find_bed_stand_points(bot, group)
    if stand_points:
        arrived = False
        for stand_d, stand in stand_points[:6]:
            if state.get('mode') != 'stay':
                return False
            print(
                f'[bed] trying stand point ({stand[0]:.1f},{stand[1]:.1f},'
                f'{stand[2]:.1f}) euclid={stand_d:.1f}',
                flush=True,
            )
            ok = navigate_to_bed_point(
                bot, state, stand[0], stand[1], stand[2],
                goal_range=0.65, timeout=16.0,
            )
            if state.get('mode') != 'stay':
                return False
            reach_d = nearest_bed_reach_distance(bot, group)
            if ok or (reach_d is not None and reach_d <= 4.3):
                arrived = True
                break
        print(
            f'[bed] arrived at bedside={arrived} '
            f'pos=({float(bot.entity.position.x):.1f},'
            f'{float(bot.entity.position.y):.1f},'
            f'{float(bot.entity.position.z):.1f}) '
            f'reach={nearest_bed_reach_distance(bot, group)}',
            flush=True,
        )
    else:
        # Walk as close as possible to the bed itself.
        navigate_to_bed_point(
            bot, state,
            nearest['x'] + 0.5, float(nearest['y']), nearest['z'] + 0.5,
            goal_range=1.8, timeout=18.0,
        )

    if state.get('mode') != 'stay':
        return False

    state['respawn_confirmed'] = False
    state['last_respawn_msg'] = None
    state['sleep_seen'] = False

    click_order = sorted(group, key=lambda c: c['d'])
    attempts = 0
    max_attempts = 6
    for _pass in range(3):
        for cand in click_order:
            if attempts >= max_attempts:
                break
            if state.get('mode') != 'stay':
                return False
            attempts += 1
            reach_d = nearest_bed_reach_distance(bot, [cand])
            if reach_d is None or reach_d > 4.3:
                print(
                    f'[bed] attempt {attempts}: too far from bed at '
                    f'({cand["x"]},{cand["y"]},{cand["z"]}) '
                    f'reach={reach_d}; moving closer',
                    flush=True,
                )
                if stand_points:
                    stand = stand_points[0][1]
                    navigate_to_bed_point(
                        bot, state, stand[0], stand[1], stand[2],
                        goal_range=0.65, timeout=10.0,
                    )
                reach_d = nearest_bed_reach_distance(bot, [cand])
                if reach_d is None or reach_d > 4.3:
                    print(
                        f'[bed] attempt {attempts}: still too far '
                        f'(reach={reach_d}); skipping',
                        flush=True,
                    )
                    continue
            block = block_at(bot, cand['x'], cand['y'], cand['z'])
            try:
                name = str(block.name) if block is not None else ''
            except Exception:
                name = ''
            if not (name == 'bed' or name.endswith('_bed')):
                print(f'[bed] attempt {attempts}: block no longer a bed at '
                      f'({cand["x"]},{cand["y"]},{cand["z"]})', flush=True)
                continue
            state['respawn_confirmed'] = False
            state['last_respawn_msg'] = None
            state['sleep_seen'] = False
            try:
                bot.lookAt(
                    Vec3(cand['x'] + 0.5, cand['y'] + 0.55, cand['z'] + 0.5),
                    True,
                )
                time.sleep(0.15)
                bot.activateBlock(block, Vec3(0, 1, 0), Vec3(0.5, 0.5625, 0.5))
                print(f'[bed] attempt {attempts}/{max_attempts}: clicked bed at '
                      f'({cand["x"]},{cand["y"]},{cand["z"]})', flush=True)
            except Exception as exc:
                print(f'[bed] activateBlock error: {exc}', flush=True)

            deadline = time.time() + 2.2
            while time.time() < deadline:
                if state.get('respawn_confirmed'):
                    break
                try:
                    if bool(bot.isSleeping):
                        state['sleep_seen'] = True
                        break
                except Exception:
                    pass
                time.sleep(0.1)

            if state.get('respawn_confirmed') or state.get('sleep_seen'):
                print(
                    f'[bed] claim confirmed at ({cand["x"]},{cand["y"]},{cand["z"]}) '
                    f'reason={state.get("last_respawn_msg") or "sleep"}',
                    flush=True,
                )
                state['claimed_bed'] = {
                    'x': cand['x'], 'y': cand['y'], 'z': cand['z'],
                    'name': cand.get('name'),
                }
                try:
                    if bool(bot.isSleeping):
                        bot.wake()
                        time.sleep(0.3)
                except Exception:
                    pass
                stop_controls(bot)
                return True
            time.sleep(0.2)
        if attempts >= max_attempts:
            break
    print(f'[bed] could not confirm bed claim after {attempts} attempt(s)', flush=True)
    stop_controls(bot)
    return False


def get_player_entity(bot, name):
    if not name:
        return None
    try:
        players = bot.players or {}
    except Exception:
        return None
    entry = None
    try:
        entry = players[name]
    except Exception:
        entry = None
    if entry is None:
        lower = name.lower()
        for key in players:
            if str(key).lower() == lower:
                try:
                    entry = players[key]
                except Exception:
                    entry = None
                break
    if entry is None:
        return None
    try:
        return entry.entity
    except Exception:
        return None


def event_field(evt, name, default=None):
    if isinstance(evt, dict):
        return evt.get(name, default)
    for accessor in (lambda: getattr(evt, name), lambda: evt[name]):
        try:
            val = accessor()
            if val is not None:
                return val
        except Exception:
            pass
    return default


def entity_id(entity):
    try:
        return entity.id
    except Exception:
        return None


def block_is_solid_at(bot, x, y, z):
    block = block_at(bot, x, y, z)
    if block is None:
        return False
    try:
        return not is_passable_name(str(block.name))
    except Exception:
        return False


def obstacles_ahead(bot, x, y, z, ux, uz, lead=0.9):
    """Return (foot_blocked, head_blocked) for the block just ahead."""
    ax = int(math.floor(x + ux * lead))
    az = int(math.floor(z + uz * lead))
    foot_y = int(math.floor(y + 0.5))
    head_y = int(math.floor(y + 1.5))
    return (
        block_is_solid_at(bot, ax, foot_y, az),
        block_is_solid_at(bot, ax, head_y, az),
    )


def rotate_2d(x, z, radians):
    cos_a = math.cos(radians)
    sin_a = math.sin(radians)
    return (x * cos_a - z * sin_a, x * sin_a + z * cos_a)


def follow_tick(bot, target, follow_state):
    """Fallback direct follow steering with simple wall avoidance."""
    now = time.time()
    entity = get_player_entity(bot, target)
    if entity is None:
        stop_controls(bot)
        return None
    try:
        pos = bot.entity.position
        tpos = entity.position
        x, y, z = float(pos.x), float(pos.y), float(pos.z)
        tx, tz = float(tpos.x), float(tpos.z)
    except Exception:
        stop_controls(bot)
        return None
    d = distance_2d(x, z, tx, tz)
    if d <= 2.5:
        stop_controls(bot)
        follow_state['avoid_until'] = 0.0
        follow_state['avoid_started'] = 0.0
        follow_state['jumping_until'] = 0.0
        follow_state['last_pos'] = (x, z)
        follow_state['last_progress'] = now
        return d

    jumping_until = follow_state.get('jumping_until', 0.0)
    if jumping_until and now >= jumping_until:
        try:
            bot.setControlState('jump', False)
        except Exception:
            pass
        follow_state['jumping_until'] = 0.0

    dx = tx - x
    dz = tz - z
    length = math.hypot(dx, dz)
    if length < 1e-6:
        stop_controls(bot)
        return d
    ux, uz = dx / length, dz / length

    avoid_until = follow_state.get('avoid_until', 0.0)
    avoid_sign = follow_state.get('avoid_sign', 1)
    if now < avoid_until:
        mx, mz = rotate_2d(ux, uz, math.radians(70.0) * avoid_sign)
    else:
        foot_blocked, head_blocked = obstacles_ahead(bot, x, y, z, ux, uz)
        if foot_blocked and not head_blocked:
            # One-block step: hop while continuing toward the target.
            if not follow_state.get('jumping_until'):
                try:
                    bot.setControlState('jump', True)
                except Exception:
                    pass
                follow_state['jumping_until'] = now + 0.25
            mx, mz = ux, uz
        elif foot_blocked or head_blocked:
            # Wall or overhang: sidestep around it for a bit before
            # reconsidering (avoids oscillating left/right at the wall).
            avoid_started = follow_state.get('avoid_started', 0.0)
            if not avoid_started or now - avoid_started > 2.5:
                avoid_sign = -avoid_sign
                avoid_started = now
                follow_state['avoid_sign'] = avoid_sign
                follow_state['avoid_started'] = avoid_started
            follow_state['avoid_until'] = now + 0.7
            mx, mz = rotate_2d(ux, uz, math.radians(70.0) * avoid_sign)
        else:
            follow_state['avoid_until'] = 0.0
            follow_state['avoid_started'] = 0.0
            mx, mz = ux, uz

    try:
        bot.look(math.atan2(-mx, mz), 0, True)
        bot.setControlState('forward', True)
    except Exception:
        pass

    last_pos = follow_state.get('last_pos')
    last_progress = follow_state.get('last_progress', now)
    if last_pos is None or distance_2d(x, z, last_pos[0], last_pos[1]) > 0.5:
        follow_state['last_pos'] = (x, z)
        follow_state['last_progress'] = now
    elif now - last_progress > 2.0 and not follow_state.get('jumping_until'):
        try:
            bot.setControlState('jump', True)
        except Exception:
            pass
        follow_state['jumping_until'] = now + 0.25
        follow_state['last_progress'] = now
    return d


def follow_tick_pathfinder(bot, state, target, follow_state):
    """Follow using mineflayer-pathfinder's dynamic GoalFollow goal."""
    now = time.time()
    entity = get_player_entity(bot, target)
    if entity is None:
        try:
            bot.pathfinder.setGoal(None)
        except Exception:
            pass
        stop_controls(bot)
        follow_state['goal_entity_id'] = None
        return None
    try:
        pos = bot.entity.position
        tpos = entity.position
        x, z = float(pos.x), float(pos.z)
        tx, tz = float(tpos.x), float(tpos.z)
    except Exception:
        stop_controls(bot)
        return None

    d = distance_2d(x, z, tx, tz)
    eid = entity_id(entity)
    goal_id = follow_state.get('goal_entity_id')
    goal_time = follow_state.get('goal_time', 0.0)
    if eid != goal_id or now - goal_time > 8.0:
        if d > 2.5:
            try:
                goal = GoalFollow(entity, 2.0)
                bot.pathfinder.setGoal(goal, True)
                follow_state['goal_entity_id'] = eid
                follow_state['goal_time'] = now
                follow_state['last_pos'] = (x, z)
                follow_state['last_progress'] = now
                print(
                    f'[follow] pathfinder goal set for {target!r} '
                    f'(entity={eid}, dist={d:.1f})',
                    flush=True,
                )
            except Exception as exc:
                print(f'[follow] pathfinder goal error: {exc}', flush=True)
        else:
            try:
                bot.pathfinder.setGoal(None)
            except Exception:
                pass
            follow_state['goal_entity_id'] = None
    else:
        last_pos = follow_state.get('last_pos')
        last_progress = follow_state.get('last_progress', now)
        if last_pos is None or distance_2d(x, z, last_pos[0], last_pos[1]) > 0.6:
            follow_state['last_pos'] = (x, z)
            follow_state['last_progress'] = now
        status = state.get('path_status')
        status_time = float(state.get('path_status_time', 0.0))
        stuck = d > 2.5 and now - last_progress > 5.0
        failed = (
            status in ('noPath', 'timeout')
            and now - status_time > 1.0
            and now - goal_time > 1.5
        )
        if d > 2.5 and (stuck or failed):
            print(
                f'[follow] pathfinder retry for {target!r} '
                f'(status={status!r}, stuck={stuck}, dist={d:.1f})',
                flush=True,
            )
            try:
                goal = GoalFollow(entity, 2.0)
                bot.pathfinder.setGoal(goal, True)
            except Exception as exc:
                print(f'[follow] pathfinder retry error: {exc}', flush=True)
            follow_state['goal_time'] = now
            follow_state['last_pos'] = (x, z)
            follow_state['last_progress'] = now
    return d


def run_bot():
    bot = mineflayer.createBot({
        'host': HOST,
        'port': PORT,
        'username': USERNAME,
        'auth': AUTH,
        'profilesFolder': PROFILES_FOLDER,
    })
    pathfinder_ok = False
    if pathfinder is not None:
        try:
            bot.loadPlugin(pathfinder.pathfinder)
        except Exception as exc:
            print(f'[pathfinder] loadPlugin error: {exc}', flush=True)

    spawned = threading.Event()
    disconnected = threading.Event()
    spawn_center = {'x': None, 'z': None}
    state = {
        'mode': 'wander',
        'follow_target': None,
        'follow_seq': 0,
        'stay_seq': 0,
        'handled_stay_seq': 0,
        'respawn_confirmed': False,
        'last_respawn_msg': None,
        'sleep_seen': False,
        'last_follow_log': 0.0,
        'claimed_bed': None,
        'path_status': '',
        'path_status_time': 0.0,
    }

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

    @On(bot, 'chat')
    def on_chat(*args):
        try:
            username = args[0] if len(args) > 0 else ''
            message = args[1] if len(args) > 1 else ''
            handle_chat(bot, state, username, message, whisper=False)
        except Exception as exc:
            print(f'[chat] handler error: {exc}', flush=True)

    @On(bot, 'whisper')
    def on_whisper(*args):
        try:
            username = args[0] if len(args) > 0 else ''
            message = args[1] if len(args) > 1 else ''
            handle_chat(bot, state, username, message, whisper=True)
        except Exception as exc:
            print(f'[chat] whisper handler error: {exc}', flush=True)

    @On(bot, 'messagestr')
    def on_messagestr(*args):
        try:
            message = str(args[0]) if args else ''
            if BED_CONFIRM_PATTERN.search(message):
                state['respawn_confirmed'] = True
                state['last_respawn_msg'] = message
                print(f'[bed] respawn confirmation: {message[:200]!r}', flush=True)
        except Exception:
            pass

    @On(bot, 'path_update')
    def on_path_update(*args):
        try:
            evt = args[0] if args else None
            status = event_field(evt, 'status', None)
            if status is None:
                return
            status_str = str(status)
            state['path_status'] = status_str
            state['path_status_time'] = time.time()
            if status_str in ('noPath', 'timeout', 'goal_reached'):
                print(f'[pathfinder] status={status_str}', flush=True)
        except Exception as exc:
            print(f'[pathfinder] path_update handler error: {exc}', flush=True)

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

        # Configure pathfinder after spawn so registry/block data and door
        # state patches are fully available.
        pathfinder_ok = setup_pathfinder(bot)

        while not disconnected.is_set():
            mode = state.get('mode', 'wander')

            if mode == 'stay':
                stop_pathfinder(bot)
                stop_controls(bot)
                stay_seq = int(state.get('stay_seq', 0))
                if stay_seq != int(state.get('handled_stay_seq', 0)):
                    print(f'[command] stay: claiming nearest bed (seq={stay_seq})', flush=True)
                    bot_chat(
                        bot,
                        "I'm staying here. Looking for the nearest bed to "
                        "claim as my spawn point.",
                    )
                    claimed = claim_nearest_bed(bot, state)
                    state['handled_stay_seq'] = stay_seq
                    stop_controls(bot)
                    bed = state.get('claimed_bed')
                    if claimed and bed:
                        bot_chat(
                            bot,
                            f"I claimed a bed at ({bed['x']}, {bed['y']}, "
                            f"{bed['z']}) as my spawn point. I'm staying here now.",
                        )
                    else:
                        bot_chat(
                            bot,
                            "I couldn't claim a bed, so I'm staying right here.",
                        )
                # Remain idle until another command arrives.
                while not disconnected.is_set() and state.get('mode') == 'stay':
                    stop_controls(bot)
                    current_seq = int(state.get('stay_seq', 0))
                    if current_seq != int(state.get('handled_stay_seq', 0)):
                        break
                    time.sleep(LOOP_INTERVAL)
                continue

            if mode == 'follow':
                target = state.get('follow_target')
                follow_seq = int(state.get('follow_seq', 0))
                use_pathfinder = bool(pathfinder_ok) and has_pathfinder(bot)
                print(
                    f'[command] following {target!r} '
                    f'(pathfinder={use_pathfinder}, seq={follow_seq})',
                    flush=True,
                )
                follow_state = {
                    'last_pos': None,
                    'last_progress': time.time(),
                    'jumping_until': 0.0,
                    'avoid_until': 0.0,
                    'avoid_started': 0.0,
                    'avoid_sign': 1,
                    'goal_entity_id': None,
                    'goal_time': 0.0,
                }
                state['path_status'] = ''
                state['path_status_time'] = 0.0
                last_log = 0.0
                try:
                    while (not disconnected.is_set()
                           and state.get('mode') == 'follow'
                           and state.get('follow_target') == target
                           and int(state.get('follow_seq', 0)) == follow_seq):
                        now = time.time()
                        try:
                            if use_pathfinder:
                                d = follow_tick_pathfinder(
                                    bot, state, target, follow_state
                                )
                            else:
                                d = follow_tick(bot, target, follow_state)
                        except Exception as exc:
                            print(f'[follow] error: {exc}', flush=True)
                            time.sleep(LOOP_INTERVAL)
                            continue
                        if now - last_log >= 5.0:
                            if d is None:
                                print(
                                    f'[follow] cannot see player {target!r}',
                                    flush=True,
                                )
                            else:
                                print(
                                    f'[follow] target={target!r} dist={d:.1f} '
                                    f'pf_status={state.get("path_status", "")!r}',
                                    flush=True,
                                )
                            last_log = now
                        time.sleep(LOOP_INTERVAL)
                finally:
                    stop_pathfinder(bot)
                    stop_controls(bot)
                continue

            # Default: wander.
            stop_pathfinder(bot)
            stop_controls(bot)
            bot_chat(bot, "I'm wandering around near spawn.")
            spawn_x = spawn_center['x']
            spawn_z = spawn_center['z']
            target_x, target_z = choose_target(spawn_x, spawn_z)
            target_time = time.time()

            last_pos = None
            last_progress_time = time.time()
            jumping_until = 0.0
            next_jump_time = time.time() + random.uniform(1.0, 3.0)

            while not disconnected.is_set() and state.get('mode') == 'wander':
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

            stop_controls(bot)
    finally:
        stop_controls(bot)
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
