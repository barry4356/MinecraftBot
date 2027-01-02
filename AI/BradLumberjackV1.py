"""BradLumberjackV1: daytime lumberjack/wanderer bot.

Spec: AI/BradLumberjackV1.txt
Logs: AI/Logs/BradLumberjackV1.txt (append-only)
"""

import datetime
import json
import math
import os
import random
import re
import threading
import time
import traceback

from javascript import require, On, globalThis

mineflayer = require('mineflayer')
pathfinder = require('mineflayer-pathfinder')
Vec3Module = require('vec3')
Vec3 = Vec3Module.Vec3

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
LOG_PATH = os.path.join(LOG_DIR, 'BradLumberjackV1.txt')
STATE_PATH = os.path.join(BASE_DIR, 'BradLumberjackV1_state.json')

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------
HOME_LIMIT = 50.0              # hard stay-within radius from bed/spawn
WANDER_RADIUS = 44.0           # target radius for daytime wandering
MIN_TARGET_DISTANCE = 8.0
ARRIVE_DISTANCE = 2.5
MAX_TARGET_AGE = 22.0
LOOP_INTERVAL = 0.2
NAV_TICK = 0.15

TREE_SEARCH_RADIUS = 30.0
LEAF_SEARCH_PAD = 4
MAX_LOGS_PER_TREE = 120
MAX_LEAVES_PER_TREE = 36
MAX_UNREACHABLE_LOGS = 4
MAX_UNREACHABLE_LEAVES = 6
MAX_LOG_ABOVE_SURFACE = 5
DROP_COLLECT_RADIUS = 14.0
FAILED_TREE_COOLDOWN = 600.0
FAILED_DROP_COOLDOWN = 60.0

CREEPER_DETECT_RADIUS = 14.0
CREEPER_LOST_DISTANCE = 18.0
CREEPER_LOST_CONFIRM = 2.5

# Minecraft day cycle: 0 sunrise, 6000 noon, 12000 sunset, 13000 night.
NIGHTFALL_TICK = 12000
RETURN_LEAD_TICKS = 600        # 30 real seconds at 20 ticks/sec
RETURN_TICK = NIGHTFALL_TICK - RETURN_LEAD_TICKS
SLEEP_START_TICK = 12541       # matches mineflayer bed.js
SLEEP_END_TICK = 23458
DAWN_START_TICK = 23000
LIGHT_SAFE_THRESHOLD = 8       # below this, zombies can be a problem

MAX_SESSIONS = 3
RECONNECT_DELAY = 5.0

WOOD_ITEM_HINTS = ('_log', '_wood', '_planks', '_stem', '_hyphae', 'log', 'planks')
SAPLING_ITEM_HINTS = ('_sapling', 'sapling', 'propagule', 'azalea')

# Replanting layout: leave room for tree canopies and keep the replanted
# grove a little away from spawn/bed instead of crowding the doorstep.
SAPLING_MIN_SPACING = 4.0          # min horizontal gap between saplings/trunks
SAPLING_MIN_SPAWN_DISTANCE = 18.0  # keep new saplings this far from spawn
SAPLING_SEARCH_RADII = (32.0, 52.0)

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
BOT_CHAT_ALIASES = ('brad', 'bradlumberjack', 'bradlumberjackv1', 'lumberjack', 'bot')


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
                try:
                    print(f'LOG WRITE ERROR: {exc}', flush=True)
                except Exception:
                    pass
            try:
                print(line, flush=True)
            except Exception:
                try:
                    print(line.encode('ascii', 'replace').decode('ascii'), flush=True)
                except Exception:
                    pass

    def section(self, title):
        self.log('=' * 72)
        self.log(title)
        self.log('=' * 72)


# ---------------------------------------------------------------------------
# JavaScript bridge helpers (mineflayer objects stay on the JS side)
# ---------------------------------------------------------------------------
FIND_BLOCKS_JS = globalThis.eval("""(function (bot, kind, maxDistance, count) {
  try {
    function matches(n) {
      n = String(n || '');
      if (kind === 'logs') return /_log$/.test(n) || /_wood$/.test(n) || /_stem$/.test(n) || /_hyphae$/.test(n) || n === 'mangrove_roots';
      if (kind === 'leaves') return n === 'leaves' || /_leaves$/.test(n);
      if (kind === 'beds') return n === 'bed' || /_bed$/.test(n);
      if (kind === 'chests') return n === 'chest' || n === 'trapped_chest' || n === 'barrel';
      if (kind === 'doors') return (n === 'door' || /_door$/.test(n)) && !n.includes('trapdoor') && !n.includes('iron');
      if (kind === 'gates') return n.includes('gate');
      return false;
    }
    var found = bot.findBlocks({
      matching: function (block) { return !!block && matches(block.name); },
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

SURFACE_AT_JS = globalThis.eval("""(function (bot, Vec3, bx, bz) {
  try {
    var x = Math.floor(bx), z = Math.floor(bz);
    var maxY = (bot.game && bot.game.height ? bot.game.height : 320) - 1;
    var sawBlock = false;
    var waterAbove = false;
    for (var y = maxY; y >= -64; y--) {
      var b = bot.blockAt(new Vec3(x, y, z));
      if (!b) continue;
      var n = String(b.name || '');
      if (n === 'air' || n === 'cave_air' || n === 'void_air') continue;
      sawBlock = true;
      if (n === 'water' || n === 'bubble_column' || n === 'kelp' || n === 'kelp_plant' || n === 'seagrass' || n === 'tall_seagrass') {
        waterAbove = true;
        continue;
      }
      if (/_leaves$/.test(n) || n === 'leaves' || /_log$/.test(n) || /_wood$/.test(n) || /_stem$/.test(n) || /_hyphae$/.test(n)) continue;
      // Skip player-built roofs/floors so being inside a house is not treated
      // as being underground in a tunnel.
      if (/(_planks$|bricks?$|_stairs$|_slab$|glass|cobblestone|terracotta|concrete|wool|_door$|trapdoor|fence|_gate$|_bed$|_wall$)/.test(n) ||
          n === 'crafting_table' || n === 'furnace' || n === 'blast_furnace' || n === 'smoker' ||
          n === 'chest' || n === 'trapped_chest' || n === 'barrel' || n === 'bookshelf' || n === 'iron_bars') continue;
      if (n === 'short_grass' || n === 'tall_grass' || n === 'grass' || n === 'fern' || n === 'large_fern' ||
          n === 'dead_bush' || n === 'dandelion' || n === 'poppy' || n === 'snow' || n === 'vine' ||
          n === 'torch' || n === 'wall_torch' || n === 'redstone_wire' || n.endsWith('_sign') || n.endsWith('_button') || n.endsWith('_pressure_plate')) continue;
      if (b.boundingBox === 'empty') continue;
      if (waterAbove) return JSON.stringify({ ok: false, water: true });
      return JSON.stringify({ ok: true, x: x, y: y, z: z, name: n, above: String((bot.blockAt(new Vec3(x, y + 1, z)) || {}).name || ''), above2: String((bot.blockAt(new Vec3(x, y + 2, z)) || {}).name || '') });
    }
    return JSON.stringify({ ok: false, unloaded: !sawBlock });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

CREEPERS_JS = globalThis.eval("""(function (bot) {
  try {
    var out = [];
    for (var k in bot.entities) {
      var e = bot.entities[k];
      if (!e || !e.position) continue;
      var n = String(e.name || '');
      if (n === 'creeper' || n.indexOf('creeper') >= 0) {
        out.push({ id: e.id, name: n, x: e.position.x, y: e.position.y, z: e.position.z });
      }
    }
    return JSON.stringify(out);
  } catch (err) {
    return JSON.stringify({ error: String(err && err.message ? err.message : err) });
  }
})""")

ITEM_DROPS_JS = globalThis.eval("""(function (bot) {
  try {
    var out = [];
    for (var k in bot.entities) {
      var e = bot.entities[k];
      if (!e || !e.position) continue;
      var n = String(e.name || '').toLowerCase();
      if (n === 'item' || n === 'item_stack' || n === 'item_entity') {
        out.push({ id: e.id, x: e.position.x, y: e.position.y, z: e.position.z });
      }
    }
    return JSON.stringify(out);
  } catch (err) {
    return JSON.stringify({ error: String(err && err.message ? err.message : err) });
  }
})""")

TREE_PARTS_JS = globalThis.eval("""(function (bot, Vec3, sx, sy, sz) {
  try {
    function isLog(n) {
      n = String(n || '');
      return n === 'mangrove_roots' || /_log$/.test(n) || /_wood$/.test(n) || /_stem$/.test(n) || /_hyphae$/.test(n);
    }
    function isLeaf(n) { n = String(n || ''); return n === 'leaves' || /_leaves$/.test(n); }
    function isPassable(b) {
      if (!b) return false;
      var n = String(b.name || '');
      if (n === 'air' || n === 'cave_air' || n === 'void_air') return true;
      if (n === 'short_grass' || n === 'tall_grass' || n === 'grass' || n === 'fern' || n === 'large_fern' ||
          n === 'dead_bush' || n === 'dandelion' || n === 'poppy' || n === 'snow' || n === 'vine' ||
          n === 'torch' || n === 'wall_torch' || n.endsWith('_sapling') || n.endsWith('_carpet')) return true;
      return b.boundingBox === 'empty' && !n.includes('water') && !n.includes('lava');
    }
    function isStandSolid(b) {
      if (!b) return false;
      var n = String(b.name || '');
      if (isLeaf(n) || isLog(n)) return false;
      if (n.includes('water') || n.includes('lava') || n === 'fire' || n === 'soul_fire' ||
          n === 'cactus' || n === 'magma_block' || n === 'sweet_berry_bush' || n === 'powder_snow') return false;
      if (n.includes('gate') || n.endsWith('_door')) return false;
      return b.boundingBox === 'block';
    }
    function key(p) { return p[0] + ',' + p[1] + ',' + p[2]; }
    var start = bot.blockAt(new Vec3(sx, sy, sz));
    if (!start || !isLog(start.name)) return JSON.stringify({ ok: false, error: 'not a log block' });
    var dirs = [];
    for (var dx = -1; dx <= 1; dx++) for (var dy = -1; dy <= 1; dy++) for (var dz = -1; dz <= 1; dz++) if (dx || dy || dz) dirs.push([dx, dy, dz]);
    var faceDirs = [[1,0,0],[-1,0,0],[0,0,1],[0,0,-1],[0,1,0],[0,-1,0]];
    var q = [[Math.floor(sx), Math.floor(sy), Math.floor(sz)]];
    var seen = {};
    var allLogs = [];
    while (q.length && allLogs.length < 120) {
      var p = q.shift();
      var k = key(p);
      if (seen[k]) continue;
      seen[k] = true;
      var b = bot.blockAt(new Vec3(p[0], p[1], p[2]));
      if (!b || !isLog(b.name)) continue;
      allLogs.push(p);
      for (var i = 0; i < faceDirs.length; i++) {
        var d = faceDirs[i];
        q.push([p[0] + d[0], p[1] + d[1], p[2] + d[2]]);
      }
      // diagonal branches (some large-oak shapes)
      for (var j = 0; j < dirs.length; j++) {
        var dd = dirs[j];
        if (Math.abs(dd[0]) + Math.abs(dd[1]) + Math.abs(dd[2]) === 2) {
          var bb = bot.blockAt(new Vec3(p[0] + dd[0], p[1] + dd[1], p[2] + dd[2]));
          if (bb && isLog(bb.name)) q.push([p[0] + dd[0], p[1] + dd[1], p[2] + dd[2]]);
        }
      }
    }
    if (!allLogs.length) return JSON.stringify({ ok: false, error: 'no logs connected' });
    var minX = allLogs[0][0], maxX = allLogs[0][0], minY = allLogs[0][1], maxY = allLogs[0][1], minZ = allLogs[0][2], maxZ = allLogs[0][2];
    for (var li = 0; li < allLogs.length; li++) {
      var l = allLogs[li];
      minX = Math.min(minX, l[0]); maxX = Math.max(maxX, l[0]);
      minY = Math.min(minY, l[1]); maxY = Math.max(maxY, l[1]);
      minZ = Math.min(minZ, l[2]); maxZ = Math.max(maxZ, l[2]);
    }

    // Cache standable ground feet Y values near the tree/bot elevation so we
    // only target logs and leaves reachable without pillaring.
    var botY = bot.entity && bot.entity.position ? Math.floor(bot.entity.position.y) : minY;
    var baseY = Math.min(minY, botY);
    var standMinY = baseY - 6;
    var standMaxY = baseY + 6;
    var colStandCache = {};
    function standableFeetInCol(cx, cz) {
      var ck = cx + ',' + cz;
      if (colStandCache[ck] !== undefined) return colStandCache[ck];
      var ys = [];
      for (var cy = standMinY; cy <= standMaxY; cy++) {
        if (!isStandSolid(bot.blockAt(new Vec3(cx, cy - 1, cz)))) continue;
        if (!isPassable(bot.blockAt(new Vec3(cx, cy, cz)))) continue;
        if (!isPassable(bot.blockAt(new Vec3(cx, cy + 1, cz)))) continue;
        ys.push(cy);
      }
      colStandCache[ck] = ys;
      return ys;
    }
    function canReachFromGround(tx, ty, tz) {
      var cx = tx + 0.5, cy = ty + 0.5, cz = tz + 0.5;
      var maxR2 = 4.35 * 4.35;
      for (var ox = -3; ox <= 3; ox++) {
        for (var oz = -3; oz <= 3; oz++) {
          if (ox * ox + oz * oz > 10) continue;
          var ys = standableFeetInCol(tx + ox, tz + oz);
          for (var yi = 0; yi < ys.length; yi++) {
            var eyeY = ys[yi] + 1.62;
            var ddx = (tx + ox + 0.5) - cx;
            var ddy = eyeY - cy;
            var ddz = (tz + oz + 0.5) - cz;
            if (ddx * ddx + ddy * ddy + ddz * ddz <= maxR2) return true;
          }
        }
      }
      return false;
    }

    var reachableLogs = [];
    for (var rl = 0; rl < allLogs.length; rl++) {
      var lp = allLogs[rl];
      if (canReachFromGround(lp[0], lp[1], lp[2])) reachableLogs.push(lp);
    }

    // Scan leaves bottom-up so ground-reachable lower canopy leaves come first,
    // and only include leaves reachable from nearby standable ground.
    var pad = 4;
    var leaves = [];
    var maxLeaves = 160;
    var leafMaxY = Math.min(maxY + 6, standMaxY + 6);
    outer:
    for (var yy = minY - 1; yy <= leafMaxY; yy++) {
      for (var xx = minX - pad; xx <= maxX + pad; xx++) {
        for (var zz = minZ - pad; zz <= maxZ + pad; zz++) {
          var lb = bot.blockAt(new Vec3(xx, yy, zz));
          if (lb && isLeaf(lb.name) && canReachFromGround(xx, yy, zz)) {
            leaves.push([xx, yy, zz]);
            if (leaves.length >= maxLeaves) break outer;
          }
        }
      }
    }
    return JSON.stringify({ ok: true, logs: reachableLogs, allLogs: allLogs, leaves: leaves });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

FIND_PLANT_SPOTS_JS = globalThis.eval("""(function (bot, Vec3, maxDistance, count, optionsJson) {
  try {
    var options = {};
    if (optionsJson) {
      try { options = JSON.parse(String(optionsJson)); } catch (e) {}
    }
    var minSpacing = Number(options.minSpacing || 0);
    var minSpawnDist = Number(options.minSpawnDist || 0);
    var hasSpawn = options.spawnX !== undefined && options.spawnX !== null &&
                   options.spawnZ !== undefined && options.spawnZ !== null;
    var spawnX = Number(options.spawnX || 0);
    var spawnZ = Number(options.spawnZ || 0);
    var excluded = Array.isArray(options.excluded) ? options.excluded : [];

    var groundNames = {
      grass_block: 1, dirt: 1, coarse_dirt: 1, podzol: 1, rooted_dirt: 1,
      moss_block: 1, mud: 1, mycelium: 1
    };
    var badStand = { water: 1, lava: 1, fire: 1, soul_fire: 1 };
    function airLike(b) {
      if (!b) return false;
      var n = String(b.name || '');
      if (n === 'air' || n === 'cave_air' || n === 'void_air') return true;
      if (n === 'short_grass' || n === 'grass' || n === 'tall_grass' || n === 'fern' || n === 'large_fern' || n === 'snow') return true;
      return false;
    }
    function solidGround(b) {
      if (!b) return false;
      var n = String(b.name || '');
      if (badStand[n] || n.includes('water') || n.includes('lava')) return false;
      if (n.includes('gate') || n.endsWith('_door') || n.endsWith('_sign') || n.endsWith('_button')) return false;
      return b.boundingBox === 'block';
    }
    function isSaplingBlock(b) {
      if (!b) return false;
      var n = String(b.name || '').toLowerCase();
      return n.indexOf('sapling') >= 0 || n.indexOf('propagule') >= 0 || n.indexOf('azalea') >= 0;
    }
    function isLogBlock(b) {
      if (!b) return false;
      var n = String(b.name || '').toLowerCase();
      return n === 'mangrove_roots' || /_log$/.test(n) || /_wood$/.test(n) || /_stem$/.test(n) || /_hyphae$/.test(n);
    }

    // Existing saplings/trunks (plus recently planted positions passed by the
    // bot) are blockers so new saplings get enough room for separate canopies.
    var blockers = [];
    if (minSpacing > 0) {
      try {
        var sapPts = bot.findBlocks({
          matching: isSaplingBlock, maxDistance: maxDistance + 6, count: 800
        });
        for (var sp = 0; sp < sapPts.length; sp++) {
          blockers.push({
            x: Math.floor(sapPts[sp].x),
            y: Math.floor(sapPts[sp].y),
            z: Math.floor(sapPts[sp].z)
          });
        }
      } catch (e1) {}
      try {
        var logPts = bot.findBlocks({
          matching: isLogBlock, maxDistance: maxDistance + 6, count: 1200
        });
        for (var lp = 0; lp < logPts.length; lp++) {
          blockers.push({
            x: Math.floor(logPts[lp].x),
            y: Math.floor(logPts[lp].y),
            z: Math.floor(logPts[lp].z)
          });
        }
      } catch (e2) {}
      for (var ex = 0; ex < excluded.length; ex++) {
        var item = excluded[ex];
        if (item && item.length >= 3) {
          blockers.push({
            x: Math.floor(Number(item[0])),
            y: Math.floor(Number(item[1])),
            z: Math.floor(Number(item[2]))
          });
        }
      }
    }

    // Scan surface columns outward from the bot rather than findBlocks(..., 600)
    // so subsurface dirt near spawn cannot crowd out valid outer spots.
    var bp = bot.entity.position;
    var bx = Math.floor(bp.x), by = Math.floor(bp.y), bz = Math.floor(bp.z);
    var rMax = Math.floor(maxDistance);
    var rMax2 = maxDistance * maxDistance;
    var minSpawn2 = minSpawnDist * minSpawnDist;
    var minSpacing2 = minSpacing * minSpacing;
    var cols = [];
    for (var dx = -rMax; dx <= rMax; dx++) {
      for (var dz = -rMax; dz <= rMax; dz++) {
        var dist2 = dx * dx + dz * dz;
        if (dist2 > rMax2) continue;
        // Use 2-block stride outside 28 blocks to stay fast across large radii.
        if (dist2 > 28 * 28 && ((dx & 1) !== 0 || (dz & 1) !== 0)) continue;
        var cx = bx + dx, cz = bz + dz;
        if (hasSpawn && minSpawnDist > 0) {
          var sdx = (cx + 0.5) - spawnX;
          var sdz = (cz + 0.5) - spawnZ;
          if (sdx * sdx + sdz * sdz < minSpawn2) continue;
        }
        cols.push([dist2, cx, cz]);
      }
    }
    cols.sort(function (a, b) { return a[0] - b[0]; });

    var maxY = (bot.game && bot.game.height ? bot.game.height : 320) - 7;
    var topScanY = Math.min(maxY, by + 16);
    var botScanY = Math.max(-60, by - 16);
    var dirs = [[1,0],[-1,0],[0,1],[0,-1],[1,1],[1,-1],[-1,1],[-1,-1]];
    var spots = [];
    for (var i = 0; i < cols.length && spots.length < count; i++) {
      var x = cols[i][1], z = cols[i][2];
      // Find the top exposed solid block in this column near bot elevation.
      var y = null;
      var ground = null;
      for (var yy = topScanY; yy >= botScanY; yy--) {
        var blkAt = bot.blockAt(new Vec3(x, yy, z));
        if (!blkAt) continue;
        if (airLike(blkAt)) continue;
        if (groundNames[String(blkAt.name)]) {
          y = yy;
          ground = blkAt;
        }
        break;
      }
      if (y === null || !ground) continue;
      if (minSpacing > 0) {
        var targetY = y + 1;
        var spacedOk = true;
        for (var bi = 0; bi < blockers.length; bi++) {
          var bl = blockers[bi];
          if (Math.abs(bl.y - targetY) > 12) continue;
          var bdx = x - bl.x, bdz = z - bl.z;
          if (bdx * bdx + bdz * bdz < minSpacing2) { spacedOk = false; break; }
        }
        if (!spacedOk) continue;
        for (var si = 0; si < spots.length; si++) {
          var prior = spots[si];
          if (Math.abs(prior.y - y) > 12) continue;
          var pdx = x - prior.x, pdz = z - prior.z;
          if (pdx * pdx + pdz * pdz < minSpacing2) { spacedOk = false; break; }
        }
        if (!spacedOk) continue;
      }
      var okAir = true;
      for (var h = 1; h <= 5; h++) {
        if (!airLike(bot.blockAt(new Vec3(x, y + h, z)))) { okAir = false; break; }
      }
      if (!okAir) continue;
      // Reject dark caves/overhangs where a sapling would not grow.
      var ab = bot.blockAt(new Vec3(x, y + 1, z));
      var sky = Number(ab && ab.skyLight);
      var blk = Number(ab && ab.light);
      if (isFinite(sky) || isFinite(blk)) {
        var lv = Math.max(isFinite(sky) ? sky : 0, isFinite(blk) ? blk : 0);
        if (lv < 9) continue;
      }
      var bestStand = null;
      var bestD2 = 1e9;
      for (var di = 0; di < dirs.length; di++) {
        var dx2 = dirs[di][0], dz2 = dirs[di][1];
        var sx2 = x + dx2, sz2 = z + dz2;
        var sy2 = null;
        for (var cy = y - 1; cy <= y + 1; cy++) {
          var sb = bot.blockAt(new Vec3(sx2, cy, sz2));
          if (!solidGround(sb)) continue;
          if (!airLike(bot.blockAt(new Vec3(sx2, cy + 1, sz2)))) continue;
          if (!airLike(bot.blockAt(new Vec3(sx2, cy + 2, sz2)))) continue;
          sy2 = cy + 1;
          break;
        }
        if (sy2 === null) continue;
        var d2 = Math.pow(sx2 + 0.5 - bp.x, 2) + Math.pow(sz2 + 0.5 - bp.z, 2);
        if (d2 < bestD2) { bestD2 = d2; bestStand = [sx2, sy2, sz2]; }
      }
      if (!bestStand) continue;
      spots.push({ x: x, y: y, z: z, ground: String(ground.name), stand: bestStand });
    }
    spots.sort(function (a, b) {
      var da = Math.pow(a.x - bp.x, 2) + Math.pow(a.z - bp.z, 2);
      var db = Math.pow(b.x - bp.x, 2) + Math.pow(b.z - bp.z, 2);
      return da - db;
    });
    return JSON.stringify(spots);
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

    // Fence gates are always avoided and never opened, even though the
    // pathfinder's canOpenDoors flag would otherwise open them.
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
    // Pathfinder's useOne door/gate action leaves internal placement state
    // behind; with no scaffolding blocks it cleanly re-plans after opening.
    if (movements.scafoldingBlocks) movements.scafoldingBlocks = [];

    // Minecraft data reports doors with boundingBox 'block' for every state,
    // so pathfinder treats even a physically open door as solid. Correct that:
    // open doors are passable, and closed doors let the lower half trigger
    // pathfinder's built-in useOne interaction while the upper half does not
    // block the head space.
    // Also expose open doors as shape-less to postProcessPath so its waypoint
    // is placed at the centre of the doorway floor rather than on top of the
    // swung-open leaf.
    var origBlockAt = bot.__lumberjackOrigBlockAt || bot.blockAt.bind(bot);
    if (!bot.__lumberjackBlockAtPatched) {
      bot.__lumberjackOrigBlockAt = origBlockAt;
      bot.blockAt = function (pos, useExtraInfo) {
        var b = origBlockAt(pos, useExtraInfo);
        if (b && doorIds.has(b.type) && isDoorOpen(b)) {
          b.shapes = [];
          b.boundingBox = 'empty';
        }
        return b;
      };
      bot.__lumberjackBlockAtPatched = true;
    }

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

    // useOne interactions should not consume (or go negative on) the
    // pathfinder's scaffolding budget.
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

    // Make pathfinder's activateBlock wait for the server's door state change
    // so it cannot re-plan against a stale closed door and toggle it closed.
    if (!bot.__lumberjackDoorPatched) {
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
      bot.__lumberjackDoorPatched = true;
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

DIG_JS = globalThis.eval("""(async function (bot, Vec3, x, y, z, maxMs) {
  var block = null;
  try {
    block = bot.blockAt(new Vec3(x, y, z));
    if (!block) return JSON.stringify({ ok: false, error: 'block missing' });
    var beforeName = String(block.name);
    if (beforeName === 'air' || beforeName === 'cave_air' || beforeName === 'void_air') return JSON.stringify({ ok: false, gone: true, name: beforeName });
    var cx = x + 0.5, cy = y + 0.5, cz = z + 0.5;
    var work = (async function () {
      await bot.lookAt(new Vec3(cx, cy, cz), true);
      await bot.dig(block);
    })();
    var timeout = new Promise(function (_, reject) { setTimeout(function () { reject(new Error('dig timeout')); }, maxMs); });
    await Promise.race([work, timeout]);
    await new Promise(function (resolve) { setTimeout(resolve, 120); });
    var after = bot.blockAt(new Vec3(x, y, z));
    return JSON.stringify({ ok: true, before: beforeName, after: after ? String(after.name) : 'missing' });
  } catch (err) {
    try { if (typeof bot.stopDigging === 'function') bot.stopDigging(); } catch (e2) {}
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err), name: block ? String(block.name) : 'missing' });
  }
})""")

ACTIVATE_BLOCK_JS = globalThis.eval("""(async function (bot, Vec3, x, y, z) {
  try {
    var block = bot.blockAt(new Vec3(x, y, z));
    if (!block) return JSON.stringify({ ok: false, error: 'block missing' });
    await bot.activateBlock(block, new Vec3(0, 0, -1));
    return JSON.stringify({ ok: true, name: String(block.name) });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

EQUIP_JS = globalThis.eval("""(async function (bot, nameOrSuffix) {
  try {
    var items = bot.inventory.items();
    var picked = null;
    var wantEnd = nameOrSuffix.startsWith('*');
    var needle = wantEnd ? nameOrSuffix.slice(1) : nameOrSuffix;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (!it) continue;
      var n = String(it.name || '');
      if (wantEnd ? n.endsWith(needle) : n === needle) { picked = it; break; }
    }
    if (!picked) return JSON.stringify({ ok: false, error: 'not in inventory: ' + nameOrSuffix });
    await bot.equip(picked, 'hand');
    return JSON.stringify({ ok: true, name: String(picked.name), count: picked.count });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

PLACE_SAPLING_JS = globalThis.eval("""(async function (bot, Vec3, gx, gy, gz, itemName) {
  try {
    var ground = bot.blockAt(new Vec3(gx, gy, gz));
    if (!ground) return JSON.stringify({ ok: false, error: 'ground missing' });
    var item = null;
    var items = bot.inventory.items();
    for (var i = 0; i < items.length; i++) {
      if (items[i] && String(items[i].name) === String(itemName)) { item = items[i]; break; }
    }
    if (!item) return JSON.stringify({ ok: false, error: 'sapling missing from inventory' });
    await bot.equip(item, 'hand');
    await bot.lookAt(new Vec3(gx + 0.5, gy + 1.0, gz + 0.5), true);
    await bot.placeBlock(ground, new Vec3(0, 1, 0));
    await new Promise(function (resolve) { setTimeout(resolve, 160); });
    var placed = bot.blockAt(new Vec3(gx, gy + 1, gz));
    return JSON.stringify({ ok: true, placed: placed ? String(placed.name) : 'missing' });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

SLEEP_JS = globalThis.eval("""(async function (bot, Vec3, x, y, z) {
  try {
    var bed = bot.blockAt(new Vec3(x, y, z));
    if (!bed) return JSON.stringify({ ok: false, error: 'bed block missing' });
    await bot.sleep(bed);
    return JSON.stringify({ ok: true, isSleeping: !!bot.isSleeping, bed: String(bed.name) });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

WAKE_JS = globalThis.eval("""(async function (bot) {
  try {
    await bot.wake();
    return JSON.stringify({ ok: true });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")

CHEST_DEPOSIT_JS = globalThis.eval("""(async function (bot, Vec3, x, y, z) {
  var container = null;
  try {
    var block = bot.blockAt(new Vec3(x, y, z));
    if (!block) return JSON.stringify({ ok: false, error: 'chest block missing' });
    container = await bot.openContainer(block);
    var deposited = [];
    var errors = [];
    function playerItems() {
      try {
        if (container && typeof container.items === 'function') return container.items() || [];
      } catch (e0) {}
      return bot.inventory.items() || [];
    }
    for (var pass = 0; pass < 4; pass++) {
      var items = playerItems();
      if (!items.length) break;
      var moved = false;
      for (var i = 0; i < items.length; i++) {
        var item = items[i];
        if (!item) continue;
        try {
          await container.deposit(item.type, null, item.count, item.nbt);
          deposited.push({ name: String(item.name), count: item.count });
          moved = true;
        } catch (err) {
          errors.push({ name: String(item.name), error: String(err && err.message ? err.message : err) });
        }
      }
      if (!moved) break;
      await new Promise(function (resolve) { setTimeout(resolve, 120); });
    }
    await new Promise(function (resolve) { setTimeout(resolve, 180); });
    var chestItems = container.containerItems().map(function (it) {
      return { name: String(it.name), count: it.count };
    });
    var remaining = playerItems().map(function (it) {
      return { name: String(it.name), count: it.count };
    });
    return JSON.stringify({ ok: true, deposited: deposited, errors: errors, chestItems: chestItems, remaining: remaining });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  } finally {
    try { if (container) container.close(); } catch (e2) {}
  }
})""")

DOOR_INFO_JS = globalThis.eval("""(function (bot, Vec3, x, y, z) {
  try {
    var orig = bot.__lumberjackOrigBlockAt || bot.blockAt.bind(bot);
    var bx = Math.floor(x), by = Math.floor(y), bz = Math.floor(z);
    var b = orig(new Vec3(bx, by, bz));
    if (!b) return JSON.stringify({ ok: false, error: 'missing' });
    var n = String(b.name || '');
    if (!(/(^|_)door$/.test(n)) || n.indexOf('iron') >= 0 || n.indexOf('trapdoor') >= 0) {
      return JSON.stringify({ ok: false, error: 'not a wooden door: ' + n });
    }
    var p = (typeof b.getProperties === 'function' ? b.getProperties() : b._properties) || {};
    var open = p.open === true || p.open === 'true' || p.open === 1;
    var facing = String(p.facing || '').toLowerCase();
    var hinge = String(p.hinge || 'left').toLowerCase();
    // Compute the doorway passage axis and the clear channel offset away from
    // the 0.1875-thick swung-open door leaf (player half-width is 0.30).
    var axis = (facing === 'east' || facing === 'west') ? 'x' : 'z';
    var clearX = bx + 0.5;
    var clearZ = bz + 0.5;
    var altX = bx + 0.5;
    var altZ = bz + 0.5;
    if (axis === 'z') {
      var leafWest = (facing === 'north' && hinge === 'left') || (facing === 'south' && hinge === 'right');
      clearX = leafWest ? (bx + 0.62) : (bx + 0.38);
      altX = leafWest ? (bx + 0.38) : (bx + 0.62);
    } else {
      var leafNorth = (facing === 'east' && hinge === 'left') || (facing === 'west' && hinge === 'right');
      clearZ = leafNorth ? (bz + 0.62) : (bz + 0.38);
      altZ = leafNorth ? (bz + 0.38) : (bz + 0.62);
    }
    return JSON.stringify({
      ok: true,
      name: n,
      open: open,
      facing: facing,
      hinge: hinge,
      axis: axis,
      clearX: clearX,
      clearZ: clearZ,
      altX: altX,
      altZ: altZ
    });
  } catch (err) {
    return JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err) });
  }
})""")


# ---------------------------------------------------------------------------
# Small Python helpers
# ---------------------------------------------------------------------------
def get_pos(entity):
    try:
        p = entity.position
        return float(p.x), float(p.y), float(p.z)
    except Exception:
        return None


def bot_pos(bot):
    try:
        return get_pos(bot.entity)
    except Exception:
        return None


def fmt_pos(pos):
    if pos is None:
        return '(unknown)'
    try:
        return f'({pos[0]:.2f}, {pos[1]:.2f}, {pos[2]:.2f})'
    except Exception:
        return str(pos)


def dist2d(ax, az, bx, bz):
    return math.hypot(ax - bx, az - bz)


def dist3d(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def js_error_message(exc):
    js = getattr(exc, 'js', None)
    if js:
        try:
            first = str(js).strip().splitlines()[0]
        except Exception:
            first = str(js).strip()
        if first.startswith('Error:'):
            first = first[len('Error:'):].strip()
        return first
    return str(exc)


def json_call(func, *args, timeout=10):
    try:
        raw = func(*args, timeout=timeout)
    except Exception as exc:
        return {'ok': False, 'error': f'JS call failed: {js_error_message(exc)}'}
    try:
        return json.loads(str(raw))
    except Exception:
        return {'ok': False, 'error': f'unparseable JS result: {raw}'}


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


def get_block_props(block):
    if block is None:
        return None
    try:
        getter = getattr(block, 'getProperties', None)
        if callable(getter):
            return getter()
        if getter is not None:
            return getter
    except Exception:
        pass
    return None


def props_open(props):
    if props is None:
        return None
    try:
        if isinstance(props, dict) and 'open' in props:
            return bool(props.get('open'))
    except Exception:
        pass
    for accessor in (lambda: props.open, lambda: props['open']):
        try:
            value = accessor()
            if value is not None:
                return bool(value)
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


def is_water_name(name):
    if not name:
        return False
    low = name.lower()
    return ('water' in low) or low in ('bubble_column', 'kelp', 'kelp_plant', 'seagrass', 'tall_seagrass', 'ice', 'packed_ice', 'blue_ice')


def is_gate_name(name):
    return bool(name and 'gate' in name.lower())


def is_door_name(name):
    if not name:
        return False
    low = name.lower()
    return (low == 'door' or low.endswith('_door')) and 'trapdoor' not in low and 'iron' not in low


def is_sapling_name(name):
    if not name:
        return False
    low = name.lower()
    return any(h in low for h in SAPLING_ITEM_HINTS)


def inventory_counts(bot):
    out = {}
    try:
        for item in bot.inventory.items():
            if item is None:
                continue
            name = str(item.name)
            out[name] = out.get(name, 0) + int(item.count)
    except Exception:
        pass
    return out


def sapling_items(bot):
    return {name: count for name, count in inventory_counts(bot).items() if is_sapling_name(name) and count > 0}


def stop_movement(bot):
    for state in ('forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak'):
        try:
            bot.setControlState(state, False)
        except Exception:
            pass


def stop_pathfinder_raw(bot):
    try:
        bot.pathfinder.setGoal(None)
    except Exception:
        pass


def estimate_ambient_light(time_of_day, raining, storm):
    t = float(time_of_day)
    if 0.0 <= t < 11000.0:
        light = 15.0
    elif t < 13000.0:
        light = 15.0 - ((t - 11000.0) / 2000.0) * 11.0
    elif t <= 23000.0:
        light = 4.0
    elif t < 24000.0:
        light = 4.0 + ((t - 23000.0) / 1000.0) * 11.0
    else:
        light = 4.0
    if storm:
        light -= 11.0
    elif raining:
        light -= 8.0
    return max(0.0, min(15.0, light))


class BotContext:
    def __init__(self, logger, shared=None):
        self.logger = logger
        self.shared = shared if shared is not None else {}
        self.bot = None
        self.session_number = 0
        self.disconnected = False
        self.dead = False
        self.awaiting_respawn = False
        self.death_count = 0
        self.spawn_count = 0
        # Persistent home anchors survive reconnects and restarts via STATE_PATH.
        self.spawn_point = self.shared.get('spawn_point')
        self.spawn_confirmed = bool(self.shared.get('spawn_confirmed', False))
        self.bed_pos = self.shared.get('bed_pos')
        self.chest_pos = self.shared.get('chest_pos')
        self.first_login_chatted = False
        self.path_status = ''
        self.path_status_time = 0.0
        self.goal_reached_time = 0.0
        self.opened_doors = {}           # (x, y, z) -> opened_at
        self.door_last_try = {}          # (x, y, z) -> last activate attempt
        self.failed_trees = {}           # rounded tree coord -> retry_after
        self.failed_drops = {}           # drop entity key -> retry_after
        self.failed_beds = {}            # bed coord -> retry_after
        self.failed_chests = {}          # chest coord -> retry_after
        self.replant_cooldown_until = 0.0
        self.last_surface_pos = None
        self.last_dry_land = None
        self.spoken_done_episode = False
        self.after_return_hide = False
        self.last_messagestr = ''
        self.last_game_info = ''
        self.recent_chat_replies = []
        self.planted_saplings = []       # (x, y, z, planted_at) recent placements
        self.tree_count = 0
        self.logs_chopped = 0
        self.saplings_planted = 0
        self.creeper_encounters = 0
        self.last_scan_time = 0.0
        self.door_last_scan = 0.0


def read_env(ctx):
    bot = ctx.bot
    t = 0
    day = 0
    try:
        t = int(bot.time.timeOfDay)
    except Exception:
        pass
    try:
        day = int(bot.time.day)
    except Exception:
        pass
    raining = False
    thunder = 0
    try:
        raining = bool(bot.isRaining)
    except Exception:
        pass
    try:
        thunder = int(bot.thunderState)
    except Exception:
        thunder = 0
    storm = bool(raining and thunder > 0)
    light = estimate_ambient_light(t, raining, storm)
    return_time = bool(storm or (RETURN_TICK <= t <= SLEEP_END_TICK))
    sleep_ok = bool(storm or (SLEEP_START_TICK <= t <= SLEEP_END_TICK))
    too_dark = light < LIGHT_SAFE_THRESHOLD
    return {
        'time_of_day': t,
        'day': day,
        'raining': raining,
        'thunder': thunder,
        'storm': storm,
        'light': light,
        'return_time': return_time,
        'sleep_ok': sleep_ok,
        'too_dark': too_dark,
    }


def env_brief(env):
    return (
        f"time={env['time_of_day']} day={env['day']} rain={env['raining']} "
        f"thunder={env['thunder']} storm={env['storm']} light={env['light']:.1f} "
        f"return={env['return_time']} sleep_ok={env['sleep_ok']}"
    )


def within_home(ctx, x, z, limit=HOME_LIMIT):
    if ctx.spawn_point is not None:
        if dist2d(x, z, ctx.spawn_point[0], ctx.spawn_point[2]) > limit:
            return False
    if ctx.bed_pos is not None:
        if dist2d(x, z, ctx.bed_pos[0] + 0.5, ctx.bed_pos[2] + 0.5) > limit:
            return False
    return True


def home_dist(ctx, x, z):
    if ctx.spawn_point is None:
        return 0.0
    return dist2d(x, z, ctx.spawn_point[0], ctx.spawn_point[2])


def bot_chat(ctx, text):
    bot = ctx.bot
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
            ctx.logger.log(f'[chat] -> {chunk}')
        except Exception as exc:
            ctx.logger.log(f'[chat] FAILED to send {chunk!r}: {js_error_message(exc)}')


def bot_chat_names(ctx):
    names = []

    def add(value):
        if not value:
            return
        name = str(value).strip()
        if name and all(name.lower() != existing.lower() for existing in names):
            names.append(name)

    try:
        add(getattr(ctx.bot, 'username', ''))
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


def pick_pop_lyric(ctx):
    recent = getattr(ctx, 'recent_chat_replies', [])
    recent_set = set(recent[-8:])
    pool = [reply for reply in POP_LYRIC_REPLIES if reply not in recent_set]
    if not pool:
        pool = list(POP_LYRIC_REPLIES)
    reply = random.choice(pool)
    recent.append(reply)
    ctx.recent_chat_replies = recent[-8:]
    return reply


def maybe_respond_to_chat(ctx, username, message, whisper=False):
    sender = str(username or '').strip()
    text = str(message or '').strip()
    if not text:
        return False
    names = bot_chat_names(ctx)
    if sender and any(sender.lower() == name.lower() for name in names):
        return False
    if not whisper and not message_addresses_bot(text, names):
        return False
    reply = pick_pop_lyric(ctx)
    ctx.logger.log(
        f'[chat] addressed by {sender or "?"}{" (whisper)" if whisper else ""}: '
        f'{text[:160]!r} -> pop lyric reply {reply!r}'
    )
    bot_chat(ctx, reply)
    return True


def setup_pathfinder(ctx):
    bot = ctx.bot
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
        augment = json_call(AUGMENT_MOVEMENTS_JS, bot, movements)
        bot.pathfinder.setMovements(movements)
        try:
            bot.pathfinder.thinkTimeout = 5000
            bot.pathfinder.tickTimeout = 40
        except Exception:
            pass
        if not augment.get('ok'):
            ctx.logger.log(f'[pathfinder] movement patch error: {augment.get("error")}')
        ctx.logger.log(
            f'[pathfinder] configured canDig=False towers=False parkour=False '
            f'canOpenDoors=True (pathfinder-managed wooden doors) maxDropDown=3 '
            f'doors={augment.get("doorCount")} openable={augment.get("openableCount")} '
            f'avoidCount={augment.get("avoidCount")} augment_ok={augment.get("ok")}'
        )
    except Exception as exc:
        ctx.logger.log(f'[pathfinder] setup FAILED: {js_error_message(exc)}')


def find_block_coords(ctx, kind, max_distance, count=200):
    try:
        result = json_call(FIND_BLOCKS_JS, ctx.bot, kind, float(max_distance), int(count))
    except Exception as exc:
        ctx.logger.log(f'[find:{kind}] error: {js_error_message(exc)}')
        return []
    if isinstance(result, dict):
        ctx.logger.log(f'[find:{kind}] findBlocks error: {result.get("error")}')
        return []
    if not isinstance(result, list):
        return []
    out = []
    for item in result:
        try:
            out.append((int(item[0]), int(item[1]), int(item[2])))
        except Exception:
            continue
    return out


def surface_at(ctx, x, z):
    try:
        result = json_call(SURFACE_AT_JS, ctx.bot, Vec3, int(math.floor(x)), int(math.floor(z)))
    except Exception as exc:
        return {'ok': False, 'error': js_error_message(exc)}
    return result if isinstance(result, dict) else {'ok': False, 'error': 'bad surface result'}


def normalize_door_coord(ctx, x, y, z):
    below = safe_block_at(ctx.bot, x, y - 1, z)
    if is_door_name(block_name(below)):
        return (int(x), int(y - 1), int(z))
    return (int(x), int(y), int(z))


def door_open_state(ctx, coord):
    block = safe_block_at(ctx.bot, coord[0], coord[1], coord[2])
    if not is_door_name(block_name(block)):
        for dy in (1, -1):
            alt = safe_block_at(ctx.bot, coord[0], coord[1] + dy, coord[2])
            if is_door_name(block_name(alt)):
                block = alt
                break
    if not is_door_name(block_name(block)):
        return None
    return props_open(get_block_props(block))


def toggle_door(ctx, coord, want_open):
    key = normalize_door_coord(ctx, coord[0], coord[1], coord[2])
    bot = ctx.bot
    for attempt in range(1, 3):
        state = door_open_state(ctx, key)
        if state is None:
            ctx.logger.log(f'[door] {key} no longer a door')
            return False
        if state == want_open:
            return True
        for dy in (0, 1, -1):
            bx, by, bz = key[0], key[1] + dy, key[2]
            block = safe_block_at(bot, bx, by, bz)
            if not is_door_name(block_name(block)):
                continue
            res = json_call(ACTIVATE_BLOCK_JS, bot, Vec3, bx, by, bz, timeout=6)
            if not res.get('ok'):
                ctx.logger.log(
                    f'[door] activate {key} attempt {attempt} dy={dy} failed: {res.get("error")}'
                )
            time.sleep(0.15)
            state = door_open_state(ctx, key)
            if state == want_open:
                ctx.logger.log(f'[door] {cur_name(ctx, key)} {key} now {"open" if want_open else "closed"}')
                return True
        time.sleep(0.2)
    ctx.logger.log(
        f'[door] FAILED to {"open" if want_open else "close"} {key}; '
        f'state={door_open_state(ctx, key)}'
    )
    return False


def cur_name(ctx, coord):
    return block_name(safe_block_at(ctx.bot, coord[0], coord[1], coord[2])) or '?'


def list_doors(ctx, max_distance=28.0):
    coords = find_block_coords(ctx, 'doors', max_distance, 120)
    unique = {}
    for x, y, z in coords:
        key = normalize_door_coord(ctx, x, y, z)
        unique[key] = True
    return list(unique.keys())


def close_opened_doors(ctx, force=False, target=None):
    """Close wooden doors the bot has walked past (only closing; pathfinder
    itself performs all opening via canOpenDoors/useOne)."""
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return
    now = time.time()
    if not force and now - ctx.door_last_scan < 0.5:
        return
    ctx.door_last_scan = now
    try:
        doors = list_doors(ctx, 6.0)
    except Exception:
        return
    bx, by, bz = int(math.floor(pos[0])), int(math.floor(pos[1])), int(math.floor(pos[2]))
    for key in doors:
        state = door_open_state(ctx, key)
        if not state:
            ctx.opened_doors.pop(key, None)
            ctx.door_last_try.pop(key, None)
            continue
        # If the bot is physically standing in the doorway, do not shut it.
        if bx == key[0] and bz == key[2] and by in (key[1], key[1] + 1):
            ctx.opened_doors[key] = ctx.opened_doors.get(key, now)
            continue
        door_center = (key[0] + 0.5, key[1] + 0.5, key[2] + 0.5)
        reach_d = dist3d((pos[0], pos[1] + 1.4, pos[2]), door_center)
        if reach_d > 4.1:
            continue
        d = math.hypot(pos[0] - door_center[0], pos[2] - door_center[2])
        if d <= 2.1:
            # Record that the bot passed right next to this open door.
            ctx.opened_doors[key] = ctx.opened_doors.get(key, now)
        if target is not None:
            # Never slam a door shut while the bot is still heading toward it.
            to_door_x = door_center[0] - pos[0]
            to_door_z = door_center[2] - pos[2]
            to_goal_x = target[0] - pos[0]
            to_goal_z = target[1] - pos[2]
            if (to_door_x * to_goal_x + to_door_z * to_goal_z) > 0.0:
                continue
        if not force:
            if d <= 2.4:
                continue
            if key not in ctx.opened_doors:
                continue
            if now - ctx.door_last_try.get(key, 0.0) < 1.0:
                continue
        ctx.opened_doors[key] = ctx.opened_doors.get(key, now)
        ctx.door_last_try[key] = now
        ctx.logger.log(
            f'[door] closing behind {cur_name(ctx, key)} {key} d={d:.1f} force={force}'
        )
        if toggle_door(ctx, key, False):
            ctx.opened_doors.pop(key, None)
            ctx.door_last_try.pop(key, None)


def _walk_straight_to(ctx, tx, tz, door_y, stop_check, timeout_s, abort_check=None):
    bot = ctx.bot
    start = time.time()
    stop_movement(bot)
    try:
        while time.time() - start < timeout_s:
            if ctx.disconnected or ctx.dead:
                return ('interrupted', 'disconnect')
            if abort_check is not None:
                r = abort_check()
                if r:
                    return ('interrupted', r)
            pos = bot_pos(bot)
            if pos is None:
                break
            if stop_check(pos):
                return ('ok', None)
            dx = tx - pos[0]
            dz = tz - pos[2]
            if math.hypot(dx, dz) < 0.08:
                return ('ok', None)
            yaw = math.atan2(-dx, dz)
            try:
                bot.look(yaw, 0, True)
                bot.setControlState('sprint', False)
                bot.setControlState('sneak', False)
                bot.setControlState('forward', True)
                bot.setControlState('jump', pos[1] < door_y - 0.15)
            except Exception:
                pass
            time.sleep(0.06)
    finally:
        stop_movement(bot)
    return ('timeout', None)


def walk_through_blocking_door(ctx, gx, gz, abort_check=None, recent_doors=None):
    """If the bot is stuck right next to or inside a wooden doorway on the way
    to (gx, gz), open the door, align to the clear side away from the open door
    leaf, step cleanly through, and close it behind the bot.
    Returns ('crossed', key), ('interrupted', reason), or ('none', None).
    """
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return ('none', None)
    now = time.time()
    try:
        doors = list_doors(ctx, 3.2)
    except Exception:
        return ('none', None)
    if not doors:
        return ('none', None)

    candidates = []
    for key in doors:
        if recent_doors and now - recent_doors.get(key, 0.0) < 3.5:
            continue
        if abs(pos[1] - key[1]) > 1.6:
            continue
        d = dist2d(pos[0], pos[2], key[0] + 0.5, key[2] + 0.5)
        if d <= 2.3:
            candidates.append((d, key))
    if not candidates:
        return ('none', None)
    candidates.sort(key=lambda item: item[0])

    for d_door, key in candidates[:2]:
        info = json_call(DOOR_INFO_JS, bot, Vec3, key[0], key[1], key[2], timeout=6)
        if not info.get('ok'):
            continue
        axis = info.get('axis', 'z')
        door_cx, door_cz = key[0] + 0.5, key[2] + 0.5
        if axis == 'z':
            if abs(gz - door_cz) > 0.4:
                sign = 1.0 if gz > door_cz else -1.0
            else:
                sign = 1.0 if pos[2] < door_cz else -1.0
            pos_along = pos[2]
            door_c = door_cz
        else:
            if abs(gx - door_cx) > 0.4:
                sign = 1.0 if gx > door_cx else -1.0
            else:
                sign = 1.0 if pos[0] < door_cx else -1.0
            pos_along = pos[0]
            door_c = door_cx

        # Skip doors the bot has already clearly crossed toward the goal.
        if sign * (pos_along - door_c) >= 0.75:
            continue

        if recent_doors is not None:
            recent_doors[key] = time.time()
        stop_pathfinder_raw(bot)
        stop_movement(bot)
        if not info.get('open'):
            if not toggle_door(ctx, key, True):
                continue

        channels = [
            (float(info.get('clearX', door_cx)), float(info.get('clearZ', door_cz))),
            (float(info.get('altX', door_cx)), float(info.get('altZ', door_cz))),
        ]
        ctx.logger.log(
            f'[door] doorway passthrough {info.get("name")} {key} axis={axis} '
            f'facing={info.get("facing")} hinge={info.get("hinge")} sign={sign:+.0f} '
            f'from={fmt_pos(pos)} target=({gx:.1f},{gz:.1f})'
        )
        for ch_idx, (ch_x, ch_z) in enumerate(channels):
            if axis == 'z':
                entry_x, entry_z = ch_x, door_cz - sign * 1.15
                exit_x, exit_z = ch_x, door_cz + sign * 1.35
            else:
                entry_x, entry_z = door_cx - sign * 1.15, ch_z
                exit_x, exit_z = door_cx + sign * 1.35, ch_z

            # Step A: align to the clear side on the entry side of the doorway.
            res_a = _walk_straight_to(
                ctx, entry_x, entry_z, key[1],
                lambda p: dist2d(p[0], p[2], entry_x, entry_z) <= 0.24,
                timeout_s=1.2, abort_check=abort_check
            )
            if res_a[0] == 'interrupted':
                return res_a

            # Re-verify door is open before stepping through.
            if door_open_state(ctx, key) is False:
                toggle_door(ctx, key, True)

            # Step B: walk straight through the clear side to the far side.
            if axis == 'z':
                crossed_fn = lambda p: sign * (p[2] - door_cz) >= 0.95
            else:
                crossed_fn = lambda p: sign * (p[0] - door_cx) >= 0.95
            res_b = _walk_straight_to(
                ctx, exit_x, exit_z, key[1], crossed_fn,
                timeout_s=2.2, abort_check=abort_check
            )
            if res_b[0] == 'interrupted':
                return res_b

            p_after = bot_pos(bot)
            if p_after is not None:
                after_along = p_after[2] if axis == 'z' else p_after[0]
                if sign * (after_along - door_c) >= 0.65:
                    ctx.logger.log(
                        f'[door] stepped through {key} (channel {ch_idx + 1}) -> {fmt_pos(p_after)}'
                    )
                    time.sleep(0.1)
                    toggle_door(ctx, key, False)
                    ctx.opened_doors.pop(key, None)
                    ctx.door_last_try.pop(key, None)
                    return ('crossed', key)
        ctx.logger.log(f'[door] doorway passthrough did not clear {key}; pos={fmt_pos(bot_pos(bot))}')
    return ('none', None)


def set_nav_goal(ctx, goal):
    bot = ctx.bot
    ctx.path_status = ''
    ctx.path_status_time = time.time()
    ctx.goal_reached_time = 0.0
    try:
        bot.pathfinder.setGoal(goal)
        return True
    except Exception as exc:
        ctx.logger.log(f'[nav] setGoal error: {js_error_message(exc)}')
        return False


def navigate_to(
    ctx, gx, gy, gz, goal_range=2.0, timeout=25.0, allow_doors=True,
    xz_only=False, abort_check=None, label='nav', close_doors=True
):
    bot = ctx.bot
    start = time.time()
    gx, gy, gz = float(gx), float(gy), float(gz)
    if ctx.disconnected or ctx.dead:
        return ('interrupted', 'disconnect')
    stop_pathfinder_raw(bot)
    if xz_only:
        goal = GoalNearXZ(float(gx), float(gz), float(goal_range))
    else:
        goal = GoalNear(float(gx), float(gy), float(gz), float(goal_range))
    if not set_nav_goal(ctx, goal):
        return ('failed', 'goal_error')
    ctx.logger.log(
        f'[nav:{label}] start target=({gx:.1f},{gy:.1f},{gz:.1f}) range={goal_range} '
        f'from={fmt_pos(bot_pos(bot))} timeout={timeout}s xz_only={xz_only}'
    )
    last_progress = time.time()
    last_check_pos = bot_pos(bot)
    recent_doors = {}
    reached = False
    while time.time() - start < timeout:
        if ctx.disconnected or ctx.dead:
            stop_pathfinder_raw(bot)
            if close_doors:
                close_opened_doors(ctx, force=True, target=(gx, gz))
            return ('interrupted', 'disconnect')
        if abort_check is not None:
            try:
                reason = abort_check()
            except Exception as exc:
                ctx.logger.log(f'[nav:{label}] abort_check error: {exc}')
                reason = None
            if reason:
                stop_pathfinder_raw(bot)
                if close_doors:
                    close_opened_doors(ctx, force=False, target=(gx, gz))
                ctx.logger.log(
                    f'[nav:{label}] interrupted by {reason} at {fmt_pos(bot_pos(bot))} '
                    f'after {time.time() - start:.1f}s'
                )
                return ('interrupted', reason)
        pos = bot_pos(bot)
        if pos is None:
            time.sleep(NAV_TICK)
            continue
        if xz_only:
            d = dist2d(pos[0], pos[2], gx, gz)
        else:
            d = dist3d(pos, (gx, gy, gz))
        if d <= goal_range + min(0.9, goal_range * 0.45):
            reached = True
            break
        if last_check_pos is None or dist3d(pos, last_check_pos) > 0.6:
            last_check_pos = pos
            last_progress = time.time()
        if close_doors:
            close_opened_doors(ctx, force=False, target=(gx, gz))
        # If the bot stalls right next to/inside a wooden doorway (e.g. clipping
        # the swung-open door leaf or stuck inside a closed door block), step
        # cleanly through the clear side of the doorway and resume pathfinding.
        if allow_doors and (time.time() - last_progress > 2.2):
            dt_res = walk_through_blocking_door(
                ctx, gx, gz, abort_check=abort_check, recent_doors=recent_doors
            )
            if dt_res[0] == 'interrupted':
                stop_pathfinder_raw(bot)
                return ('interrupted', dt_res[1])
            if dt_res[0] == 'crossed':
                last_check_pos = bot_pos(bot)
                last_progress = time.time()
                if not set_nav_goal(ctx, goal):
                    return ('failed', 'goal_error')
                continue
        status = ctx.path_status
        status_age = time.time() - ctx.path_status_time
        if status in ('noPath', 'timeout') and status_age > 0.6:
            if allow_doors:
                dt_res = walk_through_blocking_door(
                    ctx, gx, gz, abort_check=abort_check, recent_doors=recent_doors
                )
                if dt_res[0] == 'interrupted':
                    stop_pathfinder_raw(bot)
                    return ('interrupted', dt_res[1])
                if dt_res[0] == 'crossed':
                    last_check_pos = bot_pos(bot)
                    last_progress = time.time()
                    if not set_nav_goal(ctx, goal):
                        return ('failed', 'goal_error')
                    continue
            ctx.logger.log(
                f'[nav:{label}] pathfinder status={status} at {fmt_pos(pos)} d={d:.1f} '
                f'(doors pathfinder-managed); aborting'
            )
            stop_pathfinder_raw(bot)
            if close_doors:
                close_opened_doors(ctx, force=True, target=(gx, gz))
            return ('failed', status)
        if time.time() - last_progress > 7.0:
            ctx.logger.log(
                f'[nav:{label}] no progress for 7s at {fmt_pos(pos)} d={d:.1f} '
                f'pf_status={ctx.path_status!r}; aborting'
            )
            stop_pathfinder_raw(bot)
            if close_doors:
                close_opened_doors(ctx, force=True, target=(gx, gz))
            return ('failed', 'stuck')
        time.sleep(NAV_TICK)
    stop_pathfinder_raw(bot)
    if close_doors:
        close_opened_doors(ctx, force=False, target=(gx, gz))
    if reached:
        ctx.logger.log(
            f'[nav:{label}] reached {fmt_pos(bot_pos(bot))} in {time.time() - start:.1f}s'
        )
        return ('ok', None)
    ctx.logger.log(
        f'[nav:{label}] FAILED timeout after {time.time() - start:.1f}s at '
        f'{fmt_pos(bot_pos(bot))} last_status={ctx.path_status!r}'
    )
    if close_doors:
        close_opened_doors(ctx, force=True, target=(gx, gz))
    return ('failed', 'timeout')


# ---------------------------------------------------------------------------
# Position safety: water, tunnels, creeper fleeing
# ---------------------------------------------------------------------------
def block_at_pos(ctx, x, y, z):
    return safe_block_at(ctx.bot, math.floor(x), math.floor(y), math.floor(z))


def bot_in_water(ctx):
    pos = bot_pos(ctx.bot)
    if pos is None:
        return False
    for dy in (0.1, 0.9, 1.5):
        b = block_at_pos(ctx, pos[0], pos[1] + dy, pos[2])
        if is_water_name(block_name(b)):
            return True
    return False


def recover_from_water(ctx):
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return False
    ctx.logger.log(
        f'[water] bot entered water at {fmt_pos(pos)}; last_dry={fmt_pos(ctx.last_dry_land)}; escaping'
    )
    stop_pathfinder_raw(bot)
    target = ctx.last_dry_land
    if target is None or dist2d(pos[0], pos[2], target[0], target[2]) < 1.0:
        if ctx.spawn_point is not None:
            target = ctx.spawn_point
        else:
            target = (pos[0], pos[1], pos[2] + 1.0)
    start = time.time()
    while time.time() - start < 4.5 and not ctx.disconnected and not ctx.dead:
        if not bot_in_water(ctx):
            stop_movement(bot)
            p2 = bot_pos(bot)
            if p2 is not None:
                ctx.last_dry_land = p2
            ctx.logger.log(f'[water] escaped water to {fmt_pos(bot_pos(bot))}')
            return True
        p = bot_pos(bot)
        if p is None:
            break
        dx = target[0] - p[0]
        dz = target[2] - p[2]
        if abs(dx) + abs(dz) < 0.2:
            dz = 1.0
        yaw = math.atan2(-dx, dz)
        try:
            bot.look(yaw, 0, True)
            bot.setControlState('forward', True)
            bot.setControlState('jump', True)
            bot.setControlState('sprint', True)
        except Exception:
            pass
        time.sleep(0.15)
    stop_movement(bot)
    ctx.logger.log(f'[water] escape timeout at {fmt_pos(bot_pos(bot))} target={fmt_pos(target)}')
    return not bot_in_water(ctx)


def is_underground(ctx):
    pos = bot_pos(ctx.bot)
    if pos is None:
        return False, None
    surf = surface_at(ctx, pos[0], pos[2])
    if not surf.get('ok'):
        return False, surf
    surface_y = float(surf['y']) + 1.0
    under = pos[1] < surface_y - 2.5
    return under, surf


def update_position_tracking(ctx):
    pos = bot_pos(ctx.bot)
    if pos is None:
        return
    if bot_in_water(ctx):
        return
    try:
        on_ground = bool(ctx.bot.entity.onGround)
    except Exception:
        on_ground = True
    if on_ground:
        ctx.last_dry_land = pos
    under, surf = is_underground(ctx)
    if not under:
        ctx.last_surface_pos = pos


def escape_from_tunnel(ctx):
    pos = bot_pos(ctx.bot)
    under, surf = is_underground(ctx)
    ctx.logger.log(
        f'[tunnel] bot is underground/low at {fmt_pos(pos)} surface={surf}; escaping toward daylight'
    )
    stop_pathfinder_raw(ctx.bot)
    target = ctx.last_surface_pos
    if target is None and ctx.spawn_point is not None:
        target = ctx.spawn_point
    if target is None:
        target = pos
    res = navigate_to(
        ctx, target[0], target[1], target[2], goal_range=2.5, timeout=12.0,
        allow_doors=True, abort_check=lambda: interrupt_reason(ctx, check_time=True),
        label='escape_tunnel'
    )
    if res[0] == 'ok':
        ctx.logger.log(f'[tunnel] escaped to surface at {fmt_pos(bot_pos(ctx.bot))}')
        return res
    # Fallback: walk directly toward the remembered surface position.
    ctx.logger.log(f'[tunnel] pathfinder failed ({res}); walking directly toward surface')
    start = time.time()
    bot = ctx.bot
    while time.time() - start < 4.0 and not ctx.disconnected and not ctx.dead:
        r = interrupt_reason(ctx, check_time=True)
        if r:
            stop_movement(bot)
            return ('interrupted', r)
        p = bot_pos(bot)
        if p is None:
            break
        if not is_underground(ctx)[0]:
            break
        dx = target[0] - p[0]
        dz = target[2] - p[2]
        if abs(dx) + abs(dz) < 0.3:
            break
        yaw = math.atan2(-dx, dz)
        try:
            bot.look(yaw, 0, True)
            bot.setControlState('forward', True)
            bot.setControlState('jump', True)
        except Exception:
            pass
        time.sleep(0.15)
    stop_movement(bot)
    ok = not is_underground(ctx)[0]
    ctx.logger.log(f'[tunnel] direct escape {"succeeded" if ok else "failed"} at {fmt_pos(bot_pos(bot))}')
    return ('ok' if ok else 'failed', None)


def get_creepers(ctx):
    try:
        result = json_call(CREEPERS_JS, ctx.bot)
    except Exception:
        return []
    if not isinstance(result, list):
        return []
    return result


def nearest_creeper(ctx):
    pos = bot_pos(ctx.bot)
    if pos is None:
        return None
    best = None
    for e in get_creepers(ctx):
        try:
            ep = (float(e['x']), float(e['y']), float(e['z']))
            d = dist3d(pos, ep)
        except Exception:
            continue
        if best is None or d < best[0]:
            best = (d, e, ep)
    return best


def flee_creepers(ctx):
    bot = ctx.bot
    ctx.creeper_encounters += 1
    ctx.logger.log(f'[creeper] encounter #{ctx.creeper_encounters}: fleeing')
    stop_pathfinder_raw(bot)
    stop_movement(bot)
    start = time.time()
    lost_since = None
    max_dist = 0.0
    last_log = 0.0
    last_pos_check = bot_pos(bot)
    last_move_time = time.time()
    while not ctx.disconnected and not ctx.dead:
        nearest = nearest_creeper(ctx)
        pos = bot_pos(bot)
        if pos is None:
            time.sleep(0.15)
            continue
        if nearest is None:
            dist = 999.0
            cp = None
        else:
            dist, ent, cp = nearest
        max_dist = max(max_dist, dist if dist < 900 else max_dist)
        if dist > CREEPER_LOST_DISTANCE:
            if lost_since is None:
                lost_since = time.time()
                ctx.logger.log(
                    f'[creeper] no creeper within {CREEPER_LOST_DISTANCE:.0f} blocks '
                    f'(nearest={dist:.1f}); confirming aggro loss'
                )
            stop_movement(bot)
            if time.time() - lost_since >= CREEPER_LOST_CONFIRM:
                ctx.logger.log(
                    f'[creeper] aggro lost after {time.time() - start:.1f}s '
                    f'max_dist={max_dist:.1f} at {fmt_pos(pos)}'
                )
                return
            time.sleep(0.15)
            continue
        lost_since = None
        # Direction directly away from nearest creeper.
        away_x = pos[0] - cp[0]
        away_z = pos[2] - cp[2]
        mag = math.hypot(away_x, away_z)
        if mag < 0.05:
            ang = random.uniform(0, 2 * math.pi)
            away_x, away_z = math.cos(ang), math.sin(ang)
        else:
            away_x /= mag
            away_z /= mag
        # Choose best rotated direction that stays inside home radius and avoids water/gates.
        best_vec = None
        best_score = -1e9
        angle_deg = [0, 25, -25, 50, -50, 75, -75, 100, -100, 130, -130, 160, -160, 180]
        for deg in angle_deg:
            rad = math.radians(deg)
            ca, sa = math.cos(rad), math.sin(rad)
            vx = away_x * ca - away_z * sa
            vz = away_x * sa + away_z * ca
            tx = pos[0] + vx * 2.2
            tz = pos[2] + vz * 2.2
            if not within_home(ctx, tx, tz, HOME_LIMIT):
                continue
            feet = block_at_pos(ctx, tx, pos[1] + 0.2, tz)
            body = block_at_pos(ctx, tx, pos[1] + 1.2, tz)
            below = block_at_pos(ctx, tx, pos[1] - 0.6, tz)
            fn, bn, low_n = block_name(feet), block_name(body), block_name(below)
            if is_water_name(fn) or is_water_name(bn) or is_water_name(low_n):
                continue
            if is_gate_name(fn) or is_gate_name(bn) or is_gate_name(low_n):
                continue
            blocked = False
            for blk in (feet, body):
                if blk is not None:
                    try:
                        if blk.boundingBox == 'block':
                            blocked = True
                            break
                    except Exception:
                        pass
            score = (vx * away_x + vz * away_z) * 10.0 - (8.0 if blocked else 0.0)
            if score > best_score:
                best_score = score
                best_vec = (vx, vz)
        if best_vec is None:
            # Tight boundary: try tangent directions without hard home check fallback.
            best_vec = (-away_z, away_x)
            tx, tz = pos[0] + best_vec[0] * 2.0, pos[2] + best_vec[1] * 2.0
            if not within_home(ctx, tx, tz, HOME_LIMIT):
                best_vec = (away_z, -away_x)
        vx, vz = best_vec
        yaw = math.atan2(-vx, vz)
        try:
            bot.look(yaw, 0, True)
            bot.setControlState('sprint', True)
            bot.setControlState('forward', True)
        except Exception:
            pass
        now = time.time()
        if last_pos_check is not None and dist3d(pos, last_pos_check) > 0.4:
            last_pos_check = pos
            last_move_time = now
        if now - last_move_time > 0.5:
            try:
                bot.setControlState('jump', True)
            except Exception:
                pass
            time.sleep(0.12)
            try:
                bot.setControlState('jump', False)
            except Exception:
                pass
            last_move_time = now
        if now - last_log >= 1.0:
            ctx.logger.log(
                f'[creeper] fleeing dist={dist:.1f} pos={fmt_pos(pos)} '
                f'home_dist={home_dist(ctx, pos[0], pos[2]):.1f} elapsed={now - start:.1f}s'
            )
            last_log = now
        if now - start > 45.0:
            ctx.logger.log('[creeper] flee timeout after 45s; stopping and resuming')
            break
        time.sleep(0.15)
    stop_movement(bot)
    close_opened_doors(ctx, force=False)


def interrupt_reason(ctx, check_time=True):
    if ctx.disconnected or ctx.dead:
        return 'disconnect'
    creep = nearest_creeper(ctx)
    if creep is not None and creep[0] <= CREEPER_DETECT_RADIUS:
        return 'creeper'
    if check_time:
        env = read_env(ctx)
        if env['storm']:
            return 'storm'
        if env['return_time']:
            return 'night'
        if env['too_dark']:
            return 'dark'
    return None


# ---------------------------------------------------------------------------
# Home base discovery, chest storage, bed/sleep
# ---------------------------------------------------------------------------
def _mark_bed_failed(ctx, bed_coord, seconds=600.0):
    """Cool down a bed (and its adjacent half) when it is occupied/unreachable."""
    if bed_coord is None:
        return
    until = time.time() + seconds
    bx, by, bz = bed_coord
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            ctx.failed_beds[(bx + dx, by, bz + dz)] = until
    if ctx.bed_pos == bed_coord or (
        ctx.bed_pos is not None
        and abs(ctx.bed_pos[0] - bx) <= 1
        and ctx.bed_pos[1] == by
        and abs(ctx.bed_pos[2] - bz) <= 1
    ):
        ctx.bed_pos = None
        ctx.shared.pop('bed_pos', None)


def ensure_bed(ctx, max_distance=64.0):
    bot = ctx.bot
    now = time.time()
    if ctx.bed_pos is not None:
        if now < ctx.failed_beds.get(ctx.bed_pos, 0.0):
            ctx.bed_pos = None
            ctx.shared.pop('bed_pos', None)
        else:
            b = safe_block_at(bot, ctx.bed_pos[0], ctx.bed_pos[1], ctx.bed_pos[2])
            if b is None:
                # Chunk not loaded yet (bot is far from home); keep remembered bed.
                return ctx.bed_pos
            n = block_name(b)
            if n and (n == 'bed' or n.endswith('_bed')):
                return ctx.bed_pos
            ctx.bed_pos = None
            ctx.shared.pop('bed_pos', None)
    coords = find_block_coords(ctx, 'beds', max_distance, 200)
    if not coords:
        ctx.logger.log(f'[bed] no bed found within {max_distance:.0f} blocks at {fmt_pos(bot_pos(bot))}')
        return None
    usable = [c for c in coords if now >= ctx.failed_beds.get(c, 0.0)]
    if not usable:
        usable = coords
    if ctx.spawn_confirmed and ctx.spawn_point is not None:
        anchor = ctx.spawn_point
    else:
        anchor = bot_pos(bot) or ctx.spawn_point
    if anchor is None:
        ctx.bed_pos = usable[0]
    else:
        # Prefer beds on the same elevation as the respawn/bot anchor so
        # underground or different-floor beds are not picked over home beds.
        usable.sort(
            key=lambda c: dist2d(c[0] + 0.5, c[2] + 0.5, anchor[0], anchor[2])
            + abs(c[1] - anchor[1]) * 15.0
        )
        ctx.bed_pos = usable[0]
    ctx.shared['bed_pos'] = ctx.bed_pos
    ctx.logger.log(
        f'[bed] nearest bed to spawn at {ctx.bed_pos} ({cur_name(ctx, ctx.bed_pos)})'
    )
    if ctx.spawn_confirmed:
        save_home_state(ctx)
    return ctx.bed_pos


def ensure_chest(ctx, max_distance=64.0):
    bot = ctx.bot
    now = time.time()
    if ctx.chest_pos is not None:
        if now < ctx.failed_chests.get(ctx.chest_pos, 0.0):
            ctx.chest_pos = None
            ctx.shared.pop('chest_pos', None)
        else:
            b = safe_block_at(bot, ctx.chest_pos[0], ctx.chest_pos[1], ctx.chest_pos[2])
            if b is None:
                # Chunk not loaded yet (bot is far from home); keep remembered chest.
                return ctx.chest_pos
            n = block_name(b)
            if n in ('chest', 'trapped_chest', 'barrel'):
                return ctx.chest_pos
            ctx.chest_pos = None
            ctx.shared.pop('chest_pos', None)
    coords = find_block_coords(ctx, 'chests', max_distance, 200)
    if not coords:
        ctx.logger.log(f'[chest] no chest found within {max_distance:.0f} blocks at {fmt_pos(bot_pos(bot))}')
        return None
    usable = [c for c in coords if now >= ctx.failed_chests.get(c, 0.0)]
    if not usable:
        usable = coords
    # Anchor chest selection to the bot's bed first (home chest next to bed),
    # then confirmed respawn point, then current position.
    if ctx.bed_pos is not None:
        anchor = (ctx.bed_pos[0] + 0.5, float(ctx.bed_pos[1]), ctx.bed_pos[2] + 0.5)
    elif ctx.spawn_point is not None:
        anchor = ctx.spawn_point
    else:
        anchor = bot_pos(bot)
    if anchor is None:
        ctx.chest_pos = usable[0]
    else:
        usable.sort(
            key=lambda c: dist2d(c[0] + 0.5, c[2] + 0.5, anchor[0], anchor[2])
            + abs(c[1] - anchor[1]) * 15.0
        )
        ctx.chest_pos = usable[0]
    ctx.shared['chest_pos'] = ctx.chest_pos
    ctx.logger.log(
        f'[chest] nearest chest to spawn at {ctx.chest_pos} ({cur_name(ctx, ctx.chest_pos)})'
    )
    if ctx.spawn_confirmed:
        save_home_state(ctx)
    return ctx.chest_pos


def summarize_item_list(items):
    counts = {}
    for item in items or []:
        try:
            name = str(item.get('name'))
            count = int(item.get('count', 0))
        except Exception:
            continue
        if count <= 0:
            continue
        counts[name] = counts.get(name, 0) + count
    if not counts:
        return 'empty'
    return ', '.join(f'{name} x{counts[name]}' for name in sorted(counts))


def chat_chest_contents(ctx, items):
    text = summarize_item_list(items)
    if text == 'empty':
        bot_chat(ctx, 'Chest contents: empty.')
    else:
        bot_chat(ctx, f'Chest contents: {text}.')
    ctx.logger.log(f'[chest] contents currently in chest: {text}')


def store_inventory_in_chest(ctx):
    """Walk to nearest chest, deposit everything, chat chest contents.
    Returns None on success/attempt or an interruption reason string.
    """
    bot = ctx.bot
    ctx.last_chest_ok = False
    ensure_chest(ctx, 64.0)
    if ctx.chest_pos is None:
        ctx.logger.log('[chest] cannot store: no chest found near spawn')
        bot_chat(ctx, "I couldn't find a chest near spawn to store my items.")
        return None
    before = inventory_counts(bot)
    ctx.logger.log(f'[chest] inventory before storage: {before}')
    cx, cy, cz = ctx.chest_pos
    pos = bot_pos(bot)
    if pos is None:
        return 'disconnect'
    for nav_try in range(2):
        pos = bot_pos(bot)
        if pos is None:
            return 'disconnect'
        if dist3d(pos, (cx + 0.5, cy, cz + 0.5)) <= 3.2:
            break
        res = navigate_to(
            ctx, cx, cy, cz, goal_range=2.0, timeout=22.0, allow_doors=True,
            abort_check=make_abort_check(ctx, check_time=False), label='chest'
        )
        if res[0] == 'interrupted':
            return res[1]
        pos2 = bot_pos(bot)
        if pos2 is not None and dist3d(pos2, (cx + 0.5, cy, cz + 0.5)) <= 4.2:
            break
        if nav_try == 0:
            ctx.logger.log(
                f'[chest] retry reaching chest at {ctx.chest_pos}; pos={fmt_pos(pos2)}'
            )
    pos_final = bot_pos(bot)
    if pos_final is None or dist3d(pos_final, (cx + 0.5, cy, cz + 0.5)) > 4.5:
        ctx.logger.log(
            f'[chest] FAILED to reach chest at {ctx.chest_pos}; pos={fmt_pos(pos_final)}'
        )
        if not ctx.spawn_confirmed and ctx.chest_pos is not None:
            ctx.failed_chests[ctx.chest_pos] = time.time() + 300.0
            ctx.chest_pos = None
            ctx.shared.pop('chest_pos', None)
        return None
    result = json_call(CHEST_DEPOSIT_JS, bot, Vec3, cx, cy, cz, timeout=45)
    if not result.get('ok'):
        ctx.logger.log(f'[chest] deposit FAILED: {result.get("error")}')
        return None
    ctx.last_chest_ok = True
    deposited = result.get('deposited') or []
    errors = result.get('errors') or []
    chest_items = result.get('chestItems') or []
    remaining = result.get('remaining') or []
    ctx.logger.log(
        f'[chest] deposited: {summarize_item_list(deposited)} | errors={len(errors)}'
    )
    for err in errors[:10]:
        ctx.logger.log(f'[chest] deposit error: {err}')
    ctx.logger.log(f'[chest] chest now contains: {summarize_item_list(chest_items)}')
    if remaining:
        ctx.logger.log(f'[chest] inventory remaining after deposit: {summarize_item_list(remaining)}')
    after = inventory_counts(bot)
    ctx.logger.log(f'[chest] inventory after storage: {after} (before: {before})')
    chat_chest_contents(ctx, chest_items)
    return None


def bed_half_candidates(ctx):
    bed = ensure_bed(ctx, 64.0)
    if bed is None:
        return []
    bx, by, bz = bed
    coords = []
    for dy in (0, 1, -1):
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                c = (bx + dx, by + dy, bz + dz)
                n = block_name(safe_block_at(ctx.bot, *c))
                if n and (n == 'bed' or n.endswith('_bed')):
                    coords.append(c)
    # Prefer the originally discovered/foot block first, then neighbors.
    coords.sort(key=lambda c: (0 if c == bed else 1, abs(c[1] - by), abs(c[0] - bx) + abs(c[2] - bz)))
    seen = set()
    out = []
    for c in coords:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def attempt_sleep(ctx):
    bot = ctx.bot
    bed = ensure_bed(ctx, 64.0)
    if bed is None:
        return False, 'bed not found near spawn', None
    pos = bot_pos(bot)
    if pos is not None and dist3d(pos, (bed[0] + 0.5, bed[1], bed[2] + 0.5)) > 3.0:
        res = navigate_to(
            ctx, bed[0], bed[1], bed[2], goal_range=1.8, timeout=18.0,
            allow_doors=True, abort_check=make_abort_check(ctx, check_time=False),
            label='bed'
        )
        if res[0] == 'interrupted':
            return False, f'interrupted:{res[1]}', None
    candidates = bed_half_candidates(ctx)
    if not candidates:
        return False, 'bed blocks missing', None
    last_error = 'unknown'
    for idx, coord in enumerate(candidates):
        reason_check = interrupt_reason(ctx, check_time=False)
        if reason_check:
            return False, f'interrupted:{reason_check}', None
        for nav_retry in range(2):
            ctx.logger.log(
                f'[bed] sleep attempt on {coord} ({cur_name(ctx, coord)}) '
                f'try {idx + 1}.{nav_retry + 1}'
            )
            res = json_call(SLEEP_JS, bot, Vec3, coord[0], coord[1], coord[2], timeout=12)
            if res.get('ok'):
                time.sleep(0.25)
                sleeping = False
                try:
                    sleeping = bool(bot.isSleeping)
                except Exception:
                    pass
                ctx.logger.log(
                    f'[bed] sleep accepted on {coord}; isSleeping={sleeping} '
                    f'{env_brief(read_env(ctx))}'
                )
                # Sleeping in a bed sets the player's personal respawn point.
                confirm_respawn_point(
                    ctx, (coord[0] + 0.5, float(coord[1]), coord[2] + 0.5),
                    'sleep', bed_coord=coord
                )
                return True, None, coord
            err = str(res.get('error') or 'sleep failed')
            last_error = err
            ctx.logger.log(
                f'[bed] sleep FAILED on {coord}: {err} '
                f'last_game_info={ctx.last_game_info!r} {env_brief(read_env(ctx))}'
            )
            low = err.lower()
            if ('too far' in low or 'cant click' in low) and nav_retry == 0:
                ctx.logger.log(f'[bed] {err}; moving closer and retrying')
                res2 = navigate_to(
                    ctx, coord[0], coord[1], coord[2], goal_range=0.8, timeout=10.0,
                    allow_doors=True, abort_check=make_abort_check(ctx, False),
                    label='bed_closer'
                )
                if res2[0] == 'interrupted':
                    return False, f'interrupted:{res2[1]}', None
                continue
            break
        low = last_error.lower()
        if ('not night' in low or "it's not night" in low or 'thunderstorm' in low
                or 'possible' in low or 'now' in low):
            # Time/weather refusal: other bed halves will not help.
            return False, last_error, coord
        if 'occupied' in low:
            if not ctx.spawn_confirmed:
                ctx.logger.log(f'[bed] unconfirmed bed {bed} is occupied; trying another bed')
                _mark_bed_failed(ctx, bed, 600.0)
            return False, last_error, coord
        if ('monsters nearby' in low or 'not sleeping' in low or 'already sleeping' in low):
            return False, last_error, coord
        # Try the other half for structural errors.
        time.sleep(0.25)
    low_last = last_error.lower()
    if not ctx.spawn_confirmed and ('cant click' in low_last or 'too far' in low_last):
        ctx.logger.log(f'[bed] unconfirmed bed {bed} unreachable ({last_error}); cooling down')
        _mark_bed_failed(ctx, bed, 600.0)
    return False, last_error, None


def wait_for_sleep_window(ctx):
    """Wait near the bed until vanilla allows sleep or weather clears.
    If not yet next to the bed (e.g., still outside the house), retry
    navigating inside while waiting instead of standing outside the door.
    Returns 'ready', 'weather_clear', or an interruption reason.
    """
    start = time.time()
    last_log = 0.0
    last_bed_retry = 0.0
    while not ctx.disconnected and not ctx.dead:
        r = interrupt_reason(ctx, check_time=False)
        if r:
            return r
        env = read_env(ctx)
        if env['sleep_ok']:
            return 'ready'
        if not env['return_time'] and not env['storm'] and not env['too_dark']:
            ctx.logger.log(
                f'[bed] weather cleared/daylight while waiting for sleep at '
                f'{fmt_pos(bot_pos(ctx.bot))} {env_brief(env)}'
            )
            return 'weather_clear'
        now = time.time()
        bed = ctx.bed_pos
        pos = bot_pos(ctx.bot)
        if bed is not None and pos is not None and (now - last_bed_retry) >= 6.0:
            if dist3d(pos, (bed[0] + 0.5, bed[1], bed[2] + 0.5)) > 4.2:
                last_bed_retry = now
                ctx.logger.log(
                    f'[bed] still away from bed at {fmt_pos(pos)} while waiting; '
                    'retrying navigation to bed'
                )
                nres = navigate_to(
                    ctx, bed[0], bed[1], bed[2], goal_range=1.8, timeout=15.0,
                    allow_doors=True, abort_check=make_abort_check(ctx, False),
                    label='wait_bed'
                )
                if nres[0] == 'interrupted':
                    return nres[1]
                close_opened_doors(ctx, force=True)
                continue
        if now - last_log >= 5.0:
            ctx.logger.log(
                f'[bed] waiting for sleep window at {fmt_pos(bot_pos(ctx.bot))} '
                f'elapsed={now - start:.1f}s {env_brief(env)}'
            )
            last_log = now
        if now - start > 95.0:
            ctx.logger.log('[bed] wait_for_sleep_window timed out after 95s')
            return 'timeout'
        time.sleep(0.35)
    return 'disconnect'


def wait_through_night(ctx):
    """Called once bot.isSleeping is true. Returns 'morning', 'early', 'disconnect'."""
    bot = ctx.bot
    start = time.time()
    day_seen = None
    last_log = 0.0
    while not ctx.disconnected and not ctx.dead:
        try:
            sleeping = bool(bot.isSleeping)
        except Exception:
            sleeping = False
        env = read_env(ctx)
        now = time.time()
        in_morning = (
            ((not env['storm']) and (env['time_of_day'] < RETURN_TICK))
            or (env['time_of_day'] >= DAWN_START_TICK)
        )
        if not sleeping:
            if in_morning:
                ctx.logger.log(
                    f'[bed] woke up in the morning after {now - start:.1f}s {env_brief(env)}'
                )
                return 'morning'
            ctx.logger.log(
                f'[bed] woke early after {now - start:.1f}s {env_brief(env)}'
            )
            return 'early'
        if in_morning:
            if day_seen is None:
                day_seen = now
            elif now - day_seen > 1.2:
                ctx.logger.log(
                    f'[bed] still sleeping into daytime; calling wake() {env_brief(env)}'
                )
                wr = json_call(WAKE_JS, bot, timeout=8)
                ctx.logger.log(f'[bed] wake() result: {wr}')
                for _ in range(15):
                    time.sleep(0.1)
                    try:
                        if not bool(bot.isSleeping):
                            break
                    except Exception:
                        break
                ctx.logger.log(
                    f'[bed] morning wake forced at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}'
                )
                return 'morning'
        else:
            day_seen = None
        if now - last_log >= 10.0:
            ctx.logger.log(
                f'[bed] sleeping... elapsed={now - start:.1f}s isSleeping={sleeping} '
                f'{env_brief(env)}'
            )
            last_log = now
        time.sleep(0.3)
    return 'disconnect'


def morning_routine(ctx):
    bot = ctx.bot
    try:
        if bool(bot.isSleeping):
            wr = json_call(WAKE_JS, bot, timeout=8)
            ctx.logger.log(f'[morning] still sleeping; wake() result: {wr}')
            time.sleep(0.3)
    except Exception:
        pass
    wake_pos = bot_pos(bot)
    ctx.logger.log(
        f'[morning] leaving bed at {fmt_pos(wake_pos)} {env_brief(read_env(ctx))}'
    )
    if wake_pos is not None and ctx.bed_pos is not None:
        if dist2d(wake_pos[0], wake_pos[2], ctx.bed_pos[0] + 0.5, ctx.bed_pos[2] + 0.5) <= 5.0:
            confirm_respawn_point(ctx, wake_pos, 'morning_wake', bed_coord=ctx.bed_pos)
    # First thing in the morning: place any held items in the nearest chest
    # before heading back out to work.
    inv = inventory_counts(bot)
    if inv:
        ctx.logger.log(f'[morning] storing held items in chest first thing: {inv}')
        r = store_inventory_in_chest(ctx)
        if r:
            ctx.logger.log(f'[morning] chest storage interrupted by {r}')
    else:
        ctx.logger.log('[morning] inventory empty; nothing to store in chest')
    bot_chat(ctx, "Good morning! I'm up and heading out to wander and chop trees.")
    ctx.spoken_done_episode = False
    ctx.after_return_hide = False
    update_position_tracking(ctx)


# ---------------------------------------------------------------------------
# Lumberjack tasks: drops, sapling replant, tree chopping
# ---------------------------------------------------------------------------
def make_abort_check(ctx, check_time=True):
    return lambda: interrupt_reason(ctx, check_time=check_time)


def inventory_diff(before, after):
    diff = {}
    for name, count in after.items():
        delta = count - before.get(name, 0)
        if delta > 0:
            diff[name] = delta
    for name, count in before.items():
        delta = count - after.get(name, 0)
        if delta > 0:
            diff['-' + name] = delta
    return diff


def _filter_drop_candidates(ctx, center, radius, log_water=False):
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return []
    raw = json_call(ITEM_DROPS_JS, bot)
    if not isinstance(raw, list) or not raw:
        return []
    center_pos = center if center is not None else pos
    now = time.time()
    candidates = []
    for e in raw:
        try:
            ep = (float(e['x']), float(e['y']), float(e['z']))
        except Exception:
            continue
        if dist3d(ep, center_pos) > radius:
            continue
        if not within_home(ctx, ep[0], ep[2], HOME_LIMIT - 1.0):
            continue
        eid = e.get('id')
        fkey = ('id', eid) if eid is not None else ('pos', round(ep[0], 1), round(ep[1], 1), round(ep[2], 1))
        if now < ctx.failed_drops.get(fkey, 0.0):
            continue
        surface_block = block_at_pos(ctx, ep[0], ep[1], ep[2])
        if is_water_name(block_name(surface_block)):
            if log_water:
                ctx.logger.log(f'[pickup] skipping drop in water at {fmt_pos(ep)}')
            continue
        if ep[1] > pos[1] + 2.5:
            surf = surface_at(ctx, ep[0], ep[2])
            if surf.get('ok') and ep[1] > int(surf['y']) + 3.0:
                continue
        d = dist3d(ep, pos)
        candidates.append((d, ep, eid, fkey))
    candidates.sort(key=lambda item: item[0])
    return candidates


def _drop_still_present(ctx, eid, ep):
    raw = json_call(ITEM_DROPS_JS, ctx.bot)
    if not isinstance(raw, list) or not raw:
        return False
    for e in raw:
        if eid is not None and e.get('id') == eid:
            return True
        try:
            p2 = (float(e['x']), float(e['y']), float(e['z']))
            if dist3d(p2, ep) <= 0.8:
                return True
        except Exception:
            continue
    return False


def collect_drops(ctx, center=None, radius=DROP_COLLECT_RADIUS):
    """Pick up nearby dropped item entities (wood blocks, saplings, leaves drops).
    Returns an interruption reason string or None.
    """
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return 'disconnect'
    center_pos = center if center is not None else pos
    candidates = _filter_drop_candidates(ctx, center_pos, radius, log_water=True)
    if not candidates:
        return None
    before = inventory_counts(bot)
    ctx.logger.log(
        f'[pickup] {len(candidates)} drop(s) within {radius:.0f} of '
        f'{fmt_pos(center_pos)}; collecting up to 25'
    )
    attempted = 0
    for d, ep, eid, fkey in candidates[:25]:
        r = interrupt_reason(ctx, check_time=True)
        if r:
            ctx.logger.log(f'[pickup] interrupted by {r} with {attempted} attempted')
            return r
        attempted += 1
        ctx.logger.log(f'[pickup] moving to drop id={eid} at {fmt_pos(ep)} d={d:.1f}')
        res = navigate_to(
            ctx, ep[0], math.floor(ep[1]), ep[2], goal_range=0.6, timeout=10.0,
            allow_doors=True, abort_check=make_abort_check(ctx, True),
            label='pickup'
        )
        if res[0] == 'interrupted':
            return res[1]
        if res[0] != 'ok':
            ctx.logger.log(f'[pickup] could not reach drop id={eid} at {fmt_pos(ep)}')
            # Short direct walk fallback.
            start = time.time()
            while time.time() - start < 2.5 and not ctx.disconnected and not ctx.dead:
                r = interrupt_reason(ctx, check_time=True)
                if r:
                    return r
                p = bot_pos(bot)
                if p is None:
                    break
                if dist2d(p[0], p[2], ep[0], ep[2]) < 0.9:
                    break
                dx, dz = ep[0] - p[0], ep[2] - p[2]
                yaw = math.atan2(-dx, dz)
                try:
                    bot.look(yaw, 0, True)
                    bot.setControlState('forward', True)
                    bot.setControlState('jump', True)
                except Exception:
                    pass
                time.sleep(0.15)
            stop_movement(bot)
        time.sleep(0.35)
        if _drop_still_present(ctx, eid, ep):
            # Cooldown any drop that was not collected after attempting it so
            # drops behind walls/doors or on ledges never cause tight loops.
            p_after = bot_pos(bot)
            d_after = dist3d(p_after, ep) if p_after is not None else -1.0
            ctx.failed_drops[fkey] = time.time() + FAILED_DROP_COOLDOWN
            ctx.logger.log(
                f'[pickup] drop id={eid} still present ({d_after:.1f} blocks away); '
                f'cooling down {FAILED_DROP_COOLDOWN:.0f}s'
            )
        else:
            ctx.failed_drops.pop(fkey, None)
    after = inventory_counts(bot)
    diff = inventory_diff(before, after)
    gained = {k: v for k, v in diff.items() if not k.startswith('-')}
    if gained:
        ctx.logger.log(f'[pickup] collected: {gained}')
    else:
        ctx.logger.log('[pickup] no inventory change from drop collection')
    return None


def replant_saplings(ctx):
    """Immediately plant any saplings in inventory at a valid grow spot.
    Returns interruption reason string or None.
    """
    bot = ctx.bot
    planted_this_call = 0
    while not ctx.disconnected and not ctx.dead and planted_this_call < 24:
        r = interrupt_reason(ctx, check_time=True)
        if r:
            ctx.logger.log(f'[replant] interrupted ({r}) after planting {planted_this_call}')
            return r
        saplings = sapling_items(bot)
        if not saplings:
            if planted_this_call:
                ctx.logger.log(f'[replant] done; planted {planted_this_call} sapling(s)')
            return None
        item_name = sorted(saplings.keys())[0]
        if planted_this_call == 0:
            ctx.logger.log(f'[replant] saplings in inventory: {saplings}')

        # Keep track of just-planted saplings until the world update arrives,
        # and forget old entries that are no longer saplings.
        now = time.time()
        recent_planted = []
        for entry in ctx.planted_saplings:
            if len(entry) != 4:
                continue
            px, py, pz, pt = entry
            if now - pt < 15.0:
                recent_planted.append(entry)
            else:
                placed_name = block_name(safe_block_at(bot, px, py, pz))
                if is_sapling_name(placed_name):
                    recent_planted.append(entry)
        ctx.planted_saplings = recent_planted[-120:]

        anchor = ctx.spawn_point if ctx.spawn_point is not None else ctx.bed_pos
        opts = {
            'minSpacing': SAPLING_MIN_SPACING,
            'minSpawnDist': SAPLING_MIN_SPAWN_DISTANCE if anchor is not None else 0.0,
            'excluded': [[e[0], e[1], e[2]] for e in ctx.planted_saplings],
        }
        if anchor is not None:
            opts['spawnX'] = float(anchor[0])
            opts['spawnZ'] = float(anchor[2])
        opts_json = json.dumps(opts)

        spots = None
        for radius in SAPLING_SEARCH_RADII:
            raw = json_call(
                FIND_PLANT_SPOTS_JS, bot, Vec3, radius, 80, opts_json, timeout=15
            )
            if isinstance(raw, dict):
                ctx.logger.log(f'[replant] find spots error: {raw.get("error")}')
                break
            if isinstance(raw, list) and raw:
                spots = raw
                break
        if not spots:
            ctx.logger.log(
                f'[replant] no valid grow spot found near {fmt_pos(bot_pos(bot))} '
                f'for {item_name} '
                f'(min_spawn_dist={SAPLING_MIN_SPAWN_DISTANCE}, '
                f'min_spacing={SAPLING_MIN_SPACING}); leaving saplings in inventory'
            )
            return None
        ctx.logger.log(
            f'[replant] found {len(spots)} grow spot(s) within range '
            f'(min_spawn_dist={SAPLING_MIN_SPAWN_DISTANCE}, '
            f'min_spacing={SAPLING_MIN_SPACING}); trying {item_name} x{saplings[item_name]}'
        )
        placed = False
        for spot in spots[:10]:
            r = interrupt_reason(ctx, check_time=True)
            if r:
                return r
            try:
                gx = int(spot['x']); gy = int(spot['y']); gz = int(spot['z'])
                sx = int(spot['stand'][0]); sy = int(spot['stand'][1]); sz = int(spot['stand'][2])
                ground_name = str(spot.get('ground', '?'))
            except Exception:
                continue
            if not within_home(ctx, gx + 0.5, gz + 0.5, HOME_LIMIT - 2.0):
                continue
            # Re-validate just before walking there.
            above = block_name(safe_block_at(bot, gx, gy + 1, gz))
            if above not in ('air', 'cave_air', 'void_air', 'short_grass', 'grass', 'tall_grass', 'fern', 'large_fern', 'snow'):
                continue
            res = navigate_to(
                ctx, sx, sy, sz, goal_range=1.1, timeout=10.0, allow_doors=True,
                abort_check=make_abort_check(ctx, True), label='replant_spot'
            )
            if res[0] == 'interrupted':
                return res[1]
            if res[0] != 'ok':
                ctx.logger.log(f'[replant] could not reach stand {sx,sy,sz} for spot {gx,gy,gz}')
                continue
            r = interrupt_reason(ctx, check_time=True)
            if r:
                return r
            before_cnt = sapling_items(bot).get(item_name, 0)
            pres = json_call(PLACE_SAPLING_JS, bot, Vec3, gx, gy, gz, item_name, timeout=10)
            if pres.get('ok'):
                placed_block = block_name(safe_block_at(bot, gx, gy + 1, gz))
                after_cnt = sapling_items(bot).get(item_name, 0)
                if placed_block in (None, 'air', 'cave_air', 'void_air') and after_cnt >= before_cnt:
                    ctx.logger.log(
                        f'[replant] placeBlock reported ok but block above is {placed_block!r} '
                        f'and inventory stayed {before_cnt} at ({gx},{gy},{gz})'
                    )
                    continue
                ctx.saplings_planted += 1
                planted_this_call += 1
                ctx.planted_saplings.append((gx, gy + 1, gz, time.time()))
                ctx.planted_saplings = ctx.planted_saplings[-120:]
                ctx.logger.log(
                    f'[replant] planted {item_name} at ({gx},{gy+1},{gz}) on {ground_name} '
                    f'stand=({sx},{sy},{sz}); placed_block={placed_block} '
                    f'spawn_dist={home_dist(ctx, gx + 0.5, gz + 0.5):.1f} '
                    f'inventory {before_cnt}->{after_cnt} total_planted={ctx.saplings_planted}'
                )
                placed = True
                break
            ctx.logger.log(
                f'[replant] place FAILED for {item_name} at ({gx},{gy+1},{gz}) '
                f'on {ground_name}: {pres.get("error")}'
            )
        if not placed:
            ctx.logger.log(
                f'[replant] unable to place {item_name} at any of {min(len(spots), 10)} spots; stopping replant'
            )
            return None
    return None


def within_reach(ctx, x, y, z):
    pos = bot_pos(ctx.bot)
    if pos is None:
        return False
    eye = (pos[0], pos[1] + 1.62, pos[2])
    target = (x + 0.5, y + 0.5, z + 0.5)
    return dist3d(eye, target) <= 4.35


def find_nearest_tree(ctx):
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None:
        return None
    coords = find_block_coords(ctx, 'logs', TREE_SEARCH_RADIUS, 240)
    if not coords:
        return None
    now = time.time()
    candidates = []
    for c in coords:
        retry_after = ctx.failed_trees.get(c)
        if retry_after is not None:
            if now < retry_after:
                continue
            ctx.failed_trees.pop(c, None)
        if not within_home(ctx, c[0] + 0.5, c[2] + 0.5, HOME_LIMIT - 2.0):
            continue
        d = dist3d((c[0] + 0.5, c[1] + 0.5, c[2] + 0.5), pos)
        candidates.append((d, c))
    candidates.sort(key=lambda item: item[0])
    surf_cache = {}
    for d, c in candidates:
        block = safe_block_at(bot, *c)
        if block_name(block) in (None, 'air', 'cave_air', 'void_air'):
            continue
        col = (c[0], c[2])
        if col not in surf_cache:
            if len(surf_cache) >= 60:
                continue
            surf_cache[col] = surface_at(ctx, c[0], c[2])
        surf = surf_cache[col]
        if surf.get('water'):
            continue
        if surf.get('ok'):
            sy = int(surf['y'])
            # Reject underground logs and floating high-canopy logs out of reach.
            if c[1] < sy - 1 or c[1] > sy + MAX_LOG_ABOVE_SURFACE:
                continue
        elif c[1] > pos[1] + MAX_LOG_ABOVE_SURFACE:
            continue
        return c
    return None


def dig_tree_part(ctx, coord, expect_log, max_ms):
    """Returns 'dug', 'gone', 'unreachable', 'failed', or an interruption reason."""
    bot = ctx.bot
    r = interrupt_reason(ctx, check_time=True)
    if r:
        return r
    x, y, z = coord
    block = safe_block_at(bot, x, y, z)
    n = block_name(block)
    if n in (None, 'air', 'cave_air', 'void_air'):
        return 'gone'
    if expect_log:
        ok_name = ('_log' in n or '_wood' in n or '_stem' in n or '_hyphae' in n or n == 'mangrove_roots')
    else:
        ok_name = (n == 'leaves' or n.endswith('_leaves'))
    if not ok_name:
        return 'gone'
    if not within_reach(ctx, x, y, z):
        # First let the pathfinder try to find elevated terrain near the
        # block's height, then fall back to standing directly below it only
        # when not already underneath it and vertically within plausible reach.
        res = navigate_to(
            ctx, x, y, z, goal_range=2.4, timeout=7.0, allow_doors=True,
            xz_only=False, abort_check=make_abort_check(ctx, True),
            label='tree_part'
        )
        if res[0] == 'interrupted':
            return res[1]
        if not within_reach(ctx, x, y, z):
            cur_pos = bot_pos(bot)
            already_under = (
                cur_pos is not None
                and dist2d(cur_pos[0], cur_pos[2], x + 0.5, z + 0.5) <= 2.2
            )
            too_high = cur_pos is not None and (y + 0.5) - (cur_pos[1] + 1.62) > 4.6
            if not already_under and not too_high:
                res = navigate_to(
                    ctx, x, y, z, goal_range=2.0, timeout=8.0, allow_doors=True,
                    xz_only=True, abort_check=make_abort_check(ctx, True),
                    label='tree_part_xz'
                )
                if res[0] == 'interrupted':
                    return res[1]
        if not within_reach(ctx, x, y, z):
            return 'unreachable'
    r = interrupt_reason(ctx, check_time=True)
    if r:
        return r
    res = json_call(DIG_JS, bot, Vec3, x, y, z, max_ms, timeout=(max_ms / 1000.0) + 5.0)
    if res.get('ok'):
        return 'dug'
    if res.get('gone'):
        return 'gone'
    ctx.logger.log(
        f'[dig] FAILED at ({x},{y},{z}) {n}: {res.get("error")} '
        f'pos={fmt_pos(bot_pos(bot))} reach={within_reach(ctx, x, y, z)}'
    )
    return 'failed'


def harvest_tree(ctx, tree_coord):
    """Chop a tree, collect wood and saplings, and immediately replant saplings.
    Returns interruption reason string or None.
    """
    bot = ctx.bot
    tx, ty, tz = tree_coord
    ctx.tree_count += 1
    inv_before = inventory_counts(bot)
    ctx.logger.log(
        f'[tree] #{ctx.tree_count} start at ({tx},{ty},{tz}) pos={fmt_pos(bot_pos(bot))} '
        f'{env_brief(read_env(ctx))}'
    )
    parts = json_call(TREE_PARTS_JS, bot, Vec3, tx, ty, tz, timeout=12)
    if not parts.get('ok'):
        ctx.logger.log(f'[tree] parts FAILED: {parts.get("error")}; marking cooldown')
        ctx.failed_trees[tree_coord] = time.time() + FAILED_TREE_COOLDOWN
        return None
    logs = [tuple(p) for p in (parts.get('logs') or [])]
    all_logs = [tuple(p) for p in (parts.get('allLogs') or logs)]
    leaves = [tuple(p) for p in (parts.get('leaves') or [])]
    ctx.logger.log(
        f'[tree] parts: reachable_logs={len(logs)}/{len(all_logs)} '
        f'reachable_leaves={len(leaves)}'
    )

    def mark_tree_cooldown(seconds):
        until = time.time() + seconds
        for lc in all_logs:
            ctx.failed_trees[lc] = until
        ctx.failed_trees[tree_coord] = until

    if not logs:
        ctx.logger.log(
            f'[tree] #{ctx.tree_count} has no ground-reachable logs; '
            f'cooling down {len(all_logs)} log(s) for {FAILED_TREE_COOLDOWN:.0f}s'
        )
        mark_tree_cooldown(FAILED_TREE_COOLDOWN)
        return None

    equip = json_call(EQUIP_JS, bot, '*_axe', timeout=6)
    if equip.get('ok'):
        ctx.logger.log(f'[tree] equipped axe: {equip.get("name")}')
    else:
        ctx.logger.log(f'[tree] no axe available ({equip.get("error")}); using hand')
    start_pos = bot_pos(bot)
    if start_pos is None:
        start_pos = (tx + 0.5, ty + 0.5, tz + 0.5)
    logs.sort(key=lambda c: (
        c[1], dist3d((c[0] + 0.5, c[1] + 0.5, c[2] + 0.5), start_pos)
    ))

    chopped = 0
    failed = 0
    unreachable = 0
    consec_unreachable = 0
    for idx, c in enumerate(logs[:MAX_LOGS_PER_TREE]):
        if idx > 0 and idx % 3 == 0:
            r = interrupt_reason(ctx, check_time=True)
            if r:
                ctx.logger.log(
                    f'[tree] interrupted ({r}) after logs {chopped}/{len(logs)}'
                )
                mark_tree_cooldown(15.0)
                return r
        outcome = dig_tree_part(ctx, c, True, 12000)
        if outcome == 'dug':
            chopped += 1
            consec_unreachable = 0
            ctx.logs_chopped += 1
            ctx.logger.log(f'[chop] log {chopped}/{len(logs)} dug at {c}')
        elif outcome == 'unreachable':
            unreachable += 1
            consec_unreachable += 1
            ctx.logger.log(f'[chop] log unreachable at {c} from {fmt_pos(bot_pos(bot))}')
            if consec_unreachable >= MAX_UNREACHABLE_LOGS:
                ctx.logger.log(
                    f'[chop] {consec_unreachable} consecutive unreachable logs; '
                    'stopping log loop early'
                )
                break
        elif outcome == 'failed':
            failed += 1
        elif outcome in ('creeper', 'night', 'storm', 'dark', 'disconnect'):
            ctx.logger.log(f'[tree] interrupted ({outcome}) during logs ({chopped} chopped)')
            mark_tree_cooldown(15.0)
            return outcome
    ctx.logger.log(
        f'[chop] logs summary: chopped={chopped} failed={failed} unreachable={unreachable} '
        f'of {len(logs)} reachable ({len(all_logs)} total)'
    )
    if chopped < len(all_logs):
        # Cooldown every log still in this tree (including unreachable high
        # canopy logs) so it is not re-selected repeatedly.
        mark_tree_cooldown(FAILED_TREE_COOLDOWN)
    elif all_logs:
        for lc in all_logs:
            ctx.failed_trees.pop(lc, None)
        ctx.failed_trees.pop(tree_coord, None)

    if chopped == 0:
        ctx.logger.log(
            f'[tree] #{ctx.tree_count} skipped drops/leaves after chopping 0 logs'
        )
        return None

    # Collect wood drops promptly before leaves so they do not despawn.
    time.sleep(0.25)
    r = collect_drops(ctx, center=(tx + 0.5, ty + 0.5, tz + 0.5), radius=DROP_COLLECT_RADIUS)
    if r:
        return r

    # Break some ground-reachable leaves to obtain saplings (and clean canopy).
    leaves.sort(key=lambda c: (
        c[1], dist3d((c[0] + 0.5, c[1] + 0.5, c[2] + 0.5), (tx + 0.5, ty + 0.5, tz + 0.5))
    ))
    leaves_dug = 0
    leaves_skipped = 0
    consec_leaf_fail = 0
    for idx, c in enumerate(leaves):
        if leaves_dug >= MAX_LEAVES_PER_TREE:
            break
        if consec_leaf_fail >= MAX_UNREACHABLE_LEAVES or leaves_skipped >= MAX_UNREACHABLE_LEAVES * 2:
            ctx.logger.log(
                f'[leaves] stopping early after {leaves_skipped} unreachable/failed leaves '
                f'({leaves_dug} dug)'
            )
            break
        if idx > 0 and idx % 2 == 0:
            r = interrupt_reason(ctx, check_time=True)
            if r:
                ctx.logger.log(
                    f'[tree] interrupted ({r}) during leaves ({leaves_dug} dug, {len(logs)} logs chopped)'
                )
                if chopped:
                    ctx.failed_trees[tree_coord] = time.time() + 20.0
                return r
        check = block_name(safe_block_at(bot, *c))
        if check not in (None,) and not (check == 'leaves' or check.endswith('_leaves')):
            continue
        outcome = dig_tree_part(ctx, c, False, 6000)
        if outcome == 'dug':
            leaves_dug += 1
            consec_leaf_fail = 0
        elif outcome == 'unreachable':
            leaves_skipped += 1
            consec_leaf_fail += 1
        elif outcome == 'failed':
            leaves_skipped += 1
            consec_leaf_fail += 1
        elif outcome in ('creeper', 'night', 'storm', 'dark', 'disconnect'):
            ctx.logger.log(f'[tree] interrupted ({outcome}) during leaves ({leaves_dug} dug)')
            ctx.failed_trees[tree_coord] = time.time() + 20.0
            return outcome
    ctx.logger.log(f'[leaves] dug={leaves_dug} skipped={leaves_skipped} scanned={len(leaves)}')
    time.sleep(0.25)
    r = collect_drops(ctx, center=(tx + 0.5, ty + 0.5, tz + 0.5), radius=DROP_COLLECT_RADIUS + 2.0)
    if r:
        return r
    r = replant_saplings(ctx)
    if r:
        return r
    inv_after = inventory_counts(bot)
    diff = inventory_diff(inv_before, inv_after)
    gained = {k: v for k, v in diff.items() if not k.startswith('-')}
    ctx.logger.log(
        f'[tree] #{ctx.tree_count} done at ({tx},{ty},{tz}): logs={chopped}/{len(all_logs)} '
        f'leaves={leaves_dug} gained={gained} inventory_saplings={sapling_items(bot)}'
    )
    return None


# ---------------------------------------------------------------------------
# Daytime behavior, home/hide/sleep sequences
# ---------------------------------------------------------------------------
def choose_wander_target(ctx):
    bot = ctx.bot
    pos = bot_pos(bot)
    if pos is None or ctx.spawn_point is None:
        return None
    sx, sy, sz = ctx.spawn_point
    px, pz = pos[0], pos[2]
    for _ in range(70):
        if random.random() < 0.35:
            # Occasionally head for a random spot in the wider home area.
            angle = random.uniform(0, 2 * math.pi)
            radius = random.uniform(MIN_TARGET_DISTANCE, WANDER_RADIUS)
            x = sx + math.cos(angle) * radius
            z = sz + math.sin(angle) * radius
        else:
            # Mostly wander locally from the current position to keep routes
            # short and avoid crossing the whole home radius repeatedly.
            angle = random.uniform(0, 2 * math.pi)
            radius = random.uniform(MIN_TARGET_DISTANCE, min(55.0, WANDER_RADIUS))
            x = px + math.cos(angle) * radius
            z = pz + math.sin(angle) * radius
        if dist2d(x, z, px, pz) > min(75.0, HOME_LIMIT - 4.0):
            continue
        if not within_home(ctx, x, z, HOME_LIMIT - 4.0):
            continue
        surf = surface_at(ctx, x, z)
        if not surf.get('ok'):
            continue
        gy = int(surf['y'])
        if abs(gy - pos[1]) > 38:
            continue
        above = str(surf.get('above') or '')
        above2 = str(surf.get('above2') or '')
        if is_water_name(above) or is_water_name(above2):
            continue
        if above and above not in ('air', 'cave_air', 'void_air', 'short_grass', 'grass', 'tall_grass', 'fern', 'large_fern', 'snow'):
            # Don't aim inside solids/leaves; surface scan already mostly avoids this.
            continue
        return (float(x), float(gy + 1), float(z), surf)
    # Fallback: try small offsets around the current position while respecting home.
    for dx, dz in ((6, 0), (-6, 0), (0, 6), (0, -6), (4, 4), (-4, -4), (8, 3), (-8, -3)):
        tx, tz = px + dx, pz + dz
        if not within_home(ctx, tx, tz, HOME_LIMIT - 4.0):
            continue
        surf = surface_at(ctx, tx, tz)
        if surf.get('ok'):
            return (float(tx), float(int(surf['y']) + 1), float(tz), surf)
    return None


def _nearby_drops(ctx, center, radius):
    return _filter_drop_candidates(ctx, center, radius, log_water=False)


def has_daytime_work(ctx):
    now = time.time()
    if sapling_items(ctx.bot) and now >= getattr(ctx, 'replant_cooldown_until', 0.0):
        return True
    pos = bot_pos(ctx.bot)
    if pos is not None and _nearby_drops(ctx, pos, 12.0):
        return True
    if find_nearest_tree(ctx) is not None:
        return True
    return False


def handle_daytime_tasks(ctx):
    """Returns (handled_bool, interruption_reason_or_None)."""
    now = time.time()
    if sapling_items(ctx.bot) and now >= getattr(ctx, 'replant_cooldown_until', 0.0):
        before = sapling_items(ctx.bot)
        r = replant_saplings(ctx)
        if r:
            return True, r
        remain = sapling_items(ctx.bot)
        if remain:
            ctx.replant_cooldown_until = time.time() + 15.0
            ctx.logger.log(
                f'[replant] saplings still held after attempt ({before} -> {remain}); '
                f'cooldown 15s before next replant scan'
            )
        return True, None
    pos = bot_pos(ctx.bot)
    if pos is not None and _nearby_drops(ctx, pos, 12.0):
        r = collect_drops(ctx, center=pos, radius=12.0)
        if r:
            return True, r
        return True, None
    tree = find_nearest_tree(ctx)
    if tree is not None:
        r = harvest_tree(ctx, tree)
        if r:
            return True, r
        return True, None
    return False, None


def do_wander(ctx):
    bot = ctx.bot
    ctx.logger.log(f'[mode] WANDER start at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}')
    ctx.replant_cooldown_until = 0.0
    next_scan = 0.0
    nav_scan = [0.0]
    while not ctx.disconnected and not ctx.dead:
        r = interrupt_reason(ctx, check_time=True)
        if r:
            ctx.logger.log(f'[wander] interrupted by {r} at {fmt_pos(bot_pos(bot))}')
            return r
        if bot_in_water(ctx):
            recover_from_water(ctx)
            continue
        now = time.time()
        if now >= next_scan:
            next_scan = now + 0.8
            update_position_tracking(ctx)
            under, surf = is_underground(ctx)
            if under:
                er = escape_from_tunnel(ctx)
                if er[0] == 'interrupted':
                    return er[1]
                continue
            handled, reason = handle_daytime_tasks(ctx)
            if reason:
                ctx.logger.log(f'[wander] task interrupted by {reason}')
                return reason
            if handled:
                next_scan = 0.0
                continue

        target = choose_wander_target(ctx)
        if target is None:
            ctx.logger.log('[wander] could NOT choose a valid surface target; waiting')
            time.sleep(0.8)
            continue
        tx, ty, tz, surf = target
        ctx.logger.log(
            f'[wander] target=({tx:.1f},{ty:.1f},{tz:.1f}) ground={surf.get("name")} '
            f'home_dist={home_dist(ctx, tx, tz):.1f} pos={fmt_pos(bot_pos(bot))}'
        )

        def nav_abort():
            r2 = interrupt_reason(ctx, check_time=True)
            if r2:
                return r2
            if bot_in_water(ctx):
                return 'water'
            tnow = time.time()
            if tnow >= nav_scan[0]:
                nav_scan[0] = tnow + 0.9
                under2, _ = is_underground(ctx)
                if under2:
                    return 'tunnel'
                if has_daytime_work(ctx):
                    return 'task'
            return None

        res = navigate_to(
            ctx, tx, ty, tz, goal_range=2.3, timeout=18.0, allow_doors=True,
            abort_check=nav_abort, label='wander'
        )
        if res[0] == 'ok':
            ctx.logger.log(
                f'[wander] arrived near target at {fmt_pos(bot_pos(bot))} '
                f'home_dist={home_dist(ctx, bot_pos(bot)[0], bot_pos(bot)[2]):.1f}'
            )
            continue
        if res[0] == 'interrupted':
            reason = res[1]
            if reason == 'task':
                next_scan = 0.0
                continue
            if reason == 'water':
                recover_from_water(ctx)
                continue
            if reason == 'tunnel':
                er = escape_from_tunnel(ctx)
                if er[0] == 'interrupted':
                    return er[1]
                continue
            ctx.logger.log(f'[wander] navigation interrupted by {reason}')
            return reason
        ctx.logger.log(f'[wander] target unreachable/failed ({res[1]}); choosing another')
        time.sleep(0.2)
    return 'disconnect'


def _home_indoor_anchor(ctx):
    """Prefer the indoor bed/chest anchor when known so the bot waits/hides
    inside the house rather than standing outside if spawn_point was outdoors.
    """
    bed = ensure_bed(ctx, 64.0)
    if bed is not None:
        return (bed[0] + 0.5, float(bed[1]), bed[2] + 0.5)
    chest = ensure_chest(ctx, 64.0)
    if chest is not None:
        return (chest[0] + 0.5, float(chest[1]), chest[2] + 0.5)
    return ctx.spawn_point


def do_return_sequence(ctx):
    bot = ctx.bot
    ctx.logger.log(f'[mode] RETURN start at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}')
    if not ctx.spoken_done_episode:
        bot_chat(ctx, "I'm done working for the day. Returning to spawn.")
        ctx.spoken_done_episode = True
    else:
        ctx.logger.log('[return] done-working chat already sent for this episode')

    abort_no_time = make_abort_check(ctx, check_time=False)
    # 1. Walk back to the spawn/home area first when far away.
    if ctx.spawn_point is not None:
        sx, sy, sz = ctx.spawn_point
        pos = bot_pos(bot)
        if pos is None or dist2d(pos[0], pos[2], sx, sz) > 12.0:
            ctx.logger.log(f'[return] walking to spawn at {fmt_pos(ctx.spawn_point)}')
            res = navigate_to(
                ctx, sx, sy, sz, goal_range=2.5, timeout=45.0, allow_doors=True,
                abort_check=abort_no_time, label='return_spawn'
            )
            if res[0] == 'interrupted':
                return res[1]
            if res[0] != 'ok':
                ctx.logger.log(
                    f'[return] could not reach spawn cleanly at {fmt_pos(bot_pos(bot))}; '
                    'continuing to chest/bed attempt'
                )
        else:
            ctx.logger.log(f'[return] already near spawn area {fmt_pos(pos)}')
    else:
        ctx.logger.log('[return] no spawn point recorded; skipping spawn walk')

    # 2. Store everything in nearest chest and announce chest contents.
    r = store_inventory_in_chest(ctx)
    if r:
        return r

    # 3. Walk inside to the bed near spawn before waiting for the sleep window.
    bed = ensure_bed(ctx, 64.0)
    if bed is None:
        ctx.logger.log('[return] no bed available near spawn; cannot sleep')
        bot_chat(ctx, "I couldn't find my bed near spawn to sleep.")
        return 'bed_missing'
    for bed_try in range(2):
        pos = bot_pos(bot)
        if pos is not None and dist3d(pos, (bed[0] + 0.5, bed[1], bed[2] + 0.5)) <= 3.5:
            break
        res = navigate_to(
            ctx, bed[0], bed[1], bed[2], goal_range=1.8, timeout=20.0,
            allow_doors=True, abort_check=abort_no_time, label='return_bed'
        )
        if res[0] == 'interrupted':
            return res[1]
        if res[0] == 'ok':
            break
        ctx.logger.log(
            f'[return] bed navigation attempt {bed_try + 1} failed at {fmt_pos(bot_pos(bot))}'
        )
    close_opened_doors(ctx, force=True)

    window = wait_for_sleep_window(ctx)
    if window in ('creeper', 'disconnect'):
        return window
    if window == 'weather_clear':
        return 'weather_clear'
    if window == 'timeout':
        ctx.logger.log('[return] timed out waiting for sleep window')
        return 'sleep_denied'

    # 4. Last thing before sleeping: make sure any remaining items are stored.
    if inventory_counts(bot):
        ctx.logger.log('[return] storing remaining items in chest last thing before sleep')
        r2 = store_inventory_in_chest(ctx)
        if r2:
            return r2

    ok, err, coord = attempt_sleep(ctx)
    if not ok:
        if err and err.startswith('interrupted:'):
            return err.split(':', 1)[1]
        ctx.logger.log(f'[return] sleep denied: {err}')
        return 'sleep_denied'
    wake = wait_through_night(ctx)
    if wake == 'morning':
        morning_routine(ctx)
        return 'slept'
    if wake == 'disconnect':
        return 'disconnect'
    ctx.logger.log(f'[return] woke early ({wake}); returning to main loop')
    return 'sleep_denied'


def do_hide(ctx):
    bot = ctx.bot
    ctx.logger.log(
        f'[mode] HIDE start at {fmt_pos(bot_pos(bot))} after_return_hide={ctx.after_return_hide} '
        f'{env_brief(read_env(ctx))}'
    )
    bot_chat(ctx, "It's too dark outside and I can't sleep yet. Waiting at spawn.")
    abort_no_time = make_abort_check(ctx, check_time=False)
    anchor = _home_indoor_anchor(ctx)
    if anchor is not None:
        sx, sy, sz = anchor
        pos = bot_pos(bot)
        if pos is None or dist2d(pos[0], pos[2], sx, sz) > 2.5:
            res = navigate_to(
                ctx, sx, sy, sz, goal_range=2.2, timeout=35.0, allow_doors=True,
                abort_check=abort_no_time, label='hide_home'
            )
            if res[0] == 'interrupted':
                return res[1]
            if res[0] != 'ok':
                ctx.logger.log(
                    f'[hide] could not reach home cleanly at {fmt_pos(bot_pos(bot))}'
                )
    close_opened_doors(ctx, force=True)
    start = time.time()
    last_log = 0.0
    last_sleep_try = 0.0
    while not ctx.disconnected and not ctx.dead:
        r = interrupt_reason(ctx, check_time=False)
        if r:
            ctx.logger.log(f'[hide] interrupted by {r}')
            return r
        env = read_env(ctx)
        now = time.time()
        if ctx.after_return_hide:
            if env['sleep_ok']:
                if now - last_sleep_try >= 4.0:
                    last_sleep_try = now
                    # Last thing before sleeping: deposit any remaining items.
                    if inventory_counts(bot):
                        ctx.logger.log('[hide] storing remaining items in chest before sleep')
                        r_chest = store_inventory_in_chest(ctx)
                        if r_chest:
                            return r_chest
                    ok, err, coord = attempt_sleep(ctx)
                    if ok:
                        wake = wait_through_night(ctx)
                        if wake == 'morning':
                            morning_routine(ctx)
                            return 'slept'
                        if wake == 'disconnect':
                            return 'disconnect'
                        ctx.logger.log(f'[hide] woke early ({wake}); still hiding/waiting')
                    else:
                        if err and err.startswith('interrupted:'):
                            return err.split(':', 1)[1]
                        ctx.logger.log(f'[hide] sleep attempt denied: {err}')
                    # Return to the indoor home hiding spot between sleep attempts.
                    anchor = _home_indoor_anchor(ctx)
                    if anchor is not None and not ctx.disconnected and not ctx.dead:
                        sx, sy, sz = anchor
                        pnow = bot_pos(bot)
                        if pnow is None or dist2d(pnow[0], pnow[2], sx, sz) > 2.8:
                            rres = navigate_to(
                                ctx, sx, sy, sz, goal_range=2.2, timeout=30.0,
                                allow_doors=True, abort_check=abort_no_time,
                                label='hide_home_again'
                            )
                            if rres[0] == 'interrupted':
                                return rres[1]
                            close_opened_doors(ctx, force=True)
            elif (not env['return_time']) and (not env['too_dark']) and (not env['storm']):
                ctx.logger.log(
                    f'[hide] daylight/weather better after {now - start:.1f}s; resuming'
                )
                if inventory_counts(bot):
                    ctx.logger.log('[hide] storing held items in chest first thing in morning')
                    r_chest = store_inventory_in_chest(ctx)
                    if r_chest:
                        return r_chest
                bot_chat(ctx, "Morning is here. Heading back out to wander and chop trees.")
                ctx.spoken_done_episode = False
                ctx.after_return_hide = False
                ctx.replant_cooldown_until = 0.0
                return 'resume'
        else:
            if env['return_time'] or env['sleep_ok'] or env['storm']:
                ctx.logger.log(
                    f'[hide] sleep/return now possible after {now - start:.1f}s; '
                    f'{env_brief(env)}'
                )
                return 'return'
            if (not env['too_dark']) and (not env['storm']) and (not env['return_time']):
                ctx.logger.log(
                    f'[hide] weather/light improved after {now - start:.1f}s; resuming work'
                )
                bot_chat(ctx, "The weather looks better. Back to wandering.")
                ctx.spoken_done_episode = False
                ctx.after_return_hide = False
                ctx.replant_cooldown_until = 0.0
                return 'resume'
        if now - last_log >= 10.0:
            ctx.logger.log(
                f'[hide] waiting at spawn elapsed={now - start:.1f}s '
                f'pos={fmt_pos(bot_pos(bot))} {env_brief(env)}'
            )
            last_log = now
        time.sleep(0.4)
    return 'disconnect'


# ---------------------------------------------------------------------------
# Bot session and event wiring
# ---------------------------------------------------------------------------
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


def log_inventory_snapshot(ctx, label='inventory'):
    counts = inventory_counts(ctx.bot)
    if counts:
        ctx.logger.log(f'[{label}] ' + ', '.join(f'{k} x{v}' for k, v in sorted(counts.items())))
    else:
        ctx.logger.log(f'[{label}] empty')


def run_bot(logger, session_number, shared):
    logger.section(f'BradLumberjackV1 session {session_number} start')
    bot = mineflayer.createBot({
        'host': HOST,
        'port': PORT,
        'username': USERNAME,
        'auth': AUTH,
        'profilesFolder': PROFILES_FOLDER,
        'respawn': True,
    })
    ctx = BotContext(logger, shared)
    ctx.bot = bot
    ctx.session_number = session_number
    spawned = threading.Event()
    disconnected = threading.Event()

    try:
        bot.loadPlugin(pathfinder.pathfinder)
    except Exception as exc:
        logger.log(f'[startup] loadPlugin(pathfinder) error: {js_error_message(exc)}')

    @On(bot, 'login')
    def on_login(*args):
        logger.log(f'[event] login session={session_number}')

    @On(bot, 'spawn')
    def on_spawn(*args):
        ctx.spawn_count += 1
        was_respawn = bool(ctx.awaiting_respawn or ctx.dead)
        ctx.dead = False
        ctx.awaiting_respawn = False
        pos = bot_pos(bot)
        if was_respawn and pos is not None:
            # Post-death respawn: server places us at our true respawn point
            # (next to our bed). Update and persist it immediately.
            confirm_respawn_point(ctx, pos, 'respawn_after_death', reset_anchors=True)
            logger.log(
                f'[event] respawn spawn #{ctx.spawn_count} at {fmt_pos(pos)} '
                f'{env_brief(read_env(ctx))}'
            )
        elif pos is not None and ctx.spawn_point is None:
            # No persisted respawn point yet: use login position only
            # provisionally until anchored to a bed, sleep, or post-death respawn.
            ctx.spawn_point = pos
            ctx.spawn_confirmed = False
            ctx.shared['spawn_point'] = pos
            logger.log(
                f'[event] first login spawn #{ctx.spawn_count} at {fmt_pos(pos)} '
                f'(provisional until bed/respawn confirmed) {env_brief(read_env(ctx))}'
            )
        else:
            logger.log(
                f'[event] login spawn #{ctx.spawn_count} at {fmt_pos(pos)} '
                f'(keeping home respawn={fmt_pos(ctx.spawn_point)} '
                f'confirmed={ctx.spawn_confirmed}) {env_brief(read_env(ctx))}'
            )
        spawned.set()

    @On(bot, 'respawn')
    def on_respawn(*args):
        if ctx.death_count > 0 or ctx.dead:
            ctx.awaiting_respawn = True
        logger.log(f'[event] respawn packet at {fmt_pos(bot_pos(bot))} deaths={ctx.death_count}')

    @On(bot, 'death')
    def on_death(*args):
        ctx.dead = True
        ctx.awaiting_respawn = True
        ctx.death_count += 1
        stop_pathfinder_raw(bot)
        stop_movement(bot)
        logger.log(
            f'[event] death #{ctx.death_count} at {fmt_pos(bot_pos(bot))} '
            f'{env_brief(read_env(ctx))}'
        )

    @On(bot, 'sleep')
    def on_sleep(*args):
        logger.log(f'[event] sleep at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}')

    @On(bot, 'wake')
    def on_wake(*args):
        logger.log(f'[event] wake at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}')

    @On(bot, 'spawnReset')
    def on_spawn_reset(*args):
        logger.log('[event] spawnReset (bed unavailable/reset); clearing saved bed anchor')
        ctx.bed_pos = None
        ctx.spawn_confirmed = False
        ctx.shared.pop('bed_pos', None)
        ctx.shared['spawn_confirmed'] = False
        save_home_state(ctx)

    @On(bot, 'messagestr')
    def on_messagestr(*args):
        try:
            msg = str(args[0]) if args else ''
        except Exception:
            msg = ''
        if not msg:
            return
        ctx.last_messagestr = msg
        low = msg.lower()
        if any(k in low for k in ('sleep', 'bed', 'monster', 'spawn', 'chest', 'error', 'waypoint', 'teleport')):
            ctx.last_game_info = msg
        # Log chat/game messages (trim very long ones).
        logger.log(f'[chat] <= {msg[:300]}')

    @On(bot, 'chat')
    def on_chat(*args):
        try:
            username = args[0] if len(args) > 0 else ''
            message = args[1] if len(args) > 1 else ''
            maybe_respond_to_chat(ctx, username, message, whisper=False)
        except Exception as exc:
            logger.log(f'[chat] handler error: {exc}')

    @On(bot, 'whisper')
    def on_whisper(*args):
        try:
            username = args[0] if len(args) > 0 else ''
            message = args[1] if len(args) > 1 else ''
            maybe_respond_to_chat(ctx, username, message, whisper=True)
        except Exception as exc:
            logger.log(f'[chat] whisper handler error: {exc}')

    @On(bot, 'path_update')
    def on_path_update(*args):
        try:
            evt = args[0] if args else None
            status = event_field(evt, 'status', None)
            if status is None:
                return
            status_str = str(status)
            prev_status = ctx.path_status
            now = time.time()
            ctx.path_status = status_str
            ctx.path_status_time = now
            if status_str == 'goal_reached':
                ctx.goal_reached_time = now
            if status_str in ('noPath', 'timeout', 'goal_reached'):
                logger.log(f'[pathfinder] status={status_str} pos={fmt_pos(bot_pos(bot))}')
            elif status_str == 'partial':
                last_partial_log = getattr(ctx, 'last_partial_log', 0.0)
                if prev_status != 'partial' or (now - last_partial_log) >= 3.0:
                    ctx.last_partial_log = now
                    logger.log(f'[pathfinder] status=partial pos={fmt_pos(bot_pos(bot))}')
        except Exception as exc:
            logger.log(f'[pathfinder] path_update handler error: {exc}')

    @On(bot, 'kicked')
    def on_kicked(*args):
        logger.log(f'[event] kicked: {args}')

    @On(bot, 'error')
    def on_error(*args):
        logger.log(f'[event] error: {args}')

    @On(bot, 'end')
    def on_end(*args):
        ctx.disconnected = True
        disconnected.set()
        logger.log(f'[event] disconnected/end: {args}')

    logger.log(f'[startup] connecting {HOST}:{PORT} as {USERNAME} profiles={PROFILES_FOLDER}')

    try:
        wait_start = time.time()
        while not disconnected.is_set() and not spawned.wait(0.5):
            if time.time() - wait_start > 90.0:
                logger.log('[startup] timed out waiting 90s for spawn; closing session')
                ctx.disconnected = True
                return
        if disconnected.is_set():
            return
        setup_pathfinder(ctx)
        logger.log(f'[session] connected at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}')
        log_inventory_snapshot(ctx, 'inventory-start')

        if not ctx.first_login_chatted:
            bot_chat(ctx, "Hello! I'm online and heading out to wander and chop trees.")
            ctx.first_login_chatted = True
        ensure_bed(ctx, 64.0)
        if not ctx.spawn_confirmed and ctx.bed_pos is not None:
            # Anchor provisional spawn to the discovered bed rather than the
            # arbitrary login coordinates until a real sleep/respawn confirms it.
            bed_anchor = (ctx.bed_pos[0] + 0.5, float(ctx.bed_pos[1]), ctx.bed_pos[2] + 0.5)
            ctx.spawn_point = bed_anchor
            ctx.shared['spawn_point'] = bed_anchor
            logger.log(f'[home] anchored provisional spawn to bed at {fmt_pos(bed_anchor)}')
        ensure_chest(ctx, 64.0)
        update_position_tracking(ctx)
        # If starting a daytime shift with leftover non-sapling items in
        # inventory, deposit them in the chest near spawn first.
        start_env = read_env(ctx)
        start_inv = inventory_counts(bot)
        if (not start_env['return_time'] and not start_env['too_dark']
                and any(not is_sapling_name(k) for k in start_inv)):
            logger.log(f'[startup] storing leftover items in chest before heading out: {start_inv}')
            store_inventory_in_chest(ctx)

        mode = 'WANDER'
        while not disconnected.is_set():
            if ctx.dead:
                logger.log('[main] waiting for respawn...')
                while ctx.dead and not disconnected.is_set():
                    time.sleep(0.4)
                if disconnected.is_set():
                    break
                logger.log(
                    f'[main] respawned at {fmt_pos(bot_pos(bot))} {env_brief(read_env(ctx))}'
                )
                ensure_bed(ctx, 64.0)
                ensure_chest(ctx, 64.0)
                mode = 'WANDER'
                ctx.spoken_done_episode = False
                ctx.after_return_hide = False
                stop_movement(bot)
                continue

            env = read_env(ctx)
            creep = nearest_creeper(ctx)
            if creep is not None and creep[0] <= CREEPER_DETECT_RADIUS:
                logger.log(
                    f'[main] creeper detected dist={creep[0]:.1f} in mode={mode}; '
                    f'pos={fmt_pos(creep[2])}'
                )
                flee_creepers(ctx)
                if disconnected.is_set() or ctx.dead:
                    continue
                env = read_env(ctx)
                if ctx.after_return_hide and (env['return_time'] or env['too_dark']):
                    mode = 'HIDE'
                elif env['return_time']:
                    mode = 'RETURN'
                elif env['too_dark']:
                    mode = 'HIDE'
                else:
                    if ctx.spoken_done_episode:
                        logger.log('[main] after fleeing, day is clear; resuming work')
                    mode = 'WANDER'
                    ctx.spoken_done_episode = False
                    ctx.after_return_hide = False
                continue

            if mode == 'WANDER':
                if env['return_time']:
                    logger.log(f'[main] return trigger from WANDER: {env_brief(env)}')
                    mode = 'RETURN'
                    continue
                if env['too_dark'] and not env['sleep_ok']:
                    logger.log(f'[main] hide trigger from WANDER: {env_brief(env)}')
                    ctx.after_return_hide = False
                    mode = 'HIDE'
                    continue
                reason = do_wander(ctx)
                if reason in ('creeper', 'disconnect'):
                    continue
                if reason == 'storm' or reason == 'night':
                    ctx.logger.log(f'[main] leaving WANDER due to {reason}')
                    mode = 'RETURN'
                elif reason == 'dark':
                    ctx.logger.log('[main] leaving WANDER due to dark')
                    ctx.after_return_hide = False
                    mode = 'HIDE'
                else:
                    time.sleep(0.3)
            elif mode == 'RETURN':
                result = do_return_sequence(ctx)
                if result in ('creeper', 'disconnect'):
                    if result == 'creeper':
                        continue
                    break
                if result == 'slept':
                    logger.log('[main] slept through night; new day begins')
                    mode = 'WANDER'
                elif result == 'weather_clear':
                    logger.log('[main] weather cleared before sleep; resuming work')
                    bot_chat(ctx, "The storm passed. Back to wandering.")
                    ctx.spoken_done_episode = False
                    ctx.after_return_hide = False
                    mode = 'WANDER'
                elif result in ('sleep_denied', 'bed_missing'):
                    env2 = read_env(ctx)
                    if env2['too_dark'] or env2['return_time'] or env2['storm']:
                        logger.log(f'[main] hiding after {result}')
                        ctx.after_return_hide = True
                        mode = 'HIDE'
                    else:
                        logger.log(f'[main] daylight/clear after {result}; resuming work')
                        ctx.spoken_done_episode = False
                        ctx.after_return_hide = False
                        mode = 'WANDER'
                else:
                    time.sleep(0.3)
            elif mode == 'HIDE':
                result = do_hide(ctx)
                if result == 'creeper':
                    continue
                if result == 'disconnect':
                    break
                if result == 'return':
                    mode = 'RETURN'
                elif result == 'slept':
                    mode = 'WANDER'
                elif result == 'resume':
                    mode = 'WANDER'
                else:
                    time.sleep(0.3)
    except Exception as exc:
        logger.log(f'[run_bot] exception: {exc}\n{traceback.format_exc()}')
    finally:
        logger.log('[cleanup] stopping bot session')
        stop_pathfinder_raw(bot)
        try:
            close_opened_doors(ctx, force=True)
        except Exception:
            pass
        stop_movement(bot)
        try:
            bot.quit()
        except Exception as exc:
            logger.log(f'[cleanup] bot.quit error: {js_error_message(exc)}')
        log_inventory_snapshot(ctx, 'inventory-session-end')
        if ctx.opened_doors:
            logger.log(f'[cleanup] doors still tracked as open: {list(ctx.opened_doors.keys())}')
        logger.log(f'[cleanup] session {session_number} finished')


def home_state_key():
    return f'{HOST}:{PORT}:{str(USERNAME).lower()}'


def load_home_state(logger):
    """Load persisted respawn/bed/chest home anchors from STATE_PATH."""
    shared = {}
    if not os.path.exists(STATE_PATH):
        return shared
    try:
        with open(STATE_PATH, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        entry = data.get(home_state_key()) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return shared
        sp = entry.get('spawn_point')
        if isinstance(sp, (list, tuple)) and len(sp) == 3:
            shared['spawn_point'] = (float(sp[0]), float(sp[1]), float(sp[2]))
        bp = entry.get('bed_pos')
        if isinstance(bp, (list, tuple)) and len(bp) == 3:
            shared['bed_pos'] = (int(bp[0]), int(bp[1]), int(bp[2]))
        cp = entry.get('chest_pos')
        if isinstance(cp, (list, tuple)) and len(cp) == 3:
            shared['chest_pos'] = (int(cp[0]), int(cp[1]), int(cp[2]))
        shared['spawn_confirmed'] = bool(entry.get('spawn_confirmed', False))
        logger.log(
            f'[home] loaded persisted home state: spawn={fmt_pos(shared.get("spawn_point"))} '
            f'bed={shared.get("bed_pos")} chest={shared.get("chest_pos")} '
            f'confirmed={shared.get("spawn_confirmed")}'
        )
    except Exception as exc:
        logger.log(f'[home] failed to load state from {STATE_PATH}: {exc}')
    return shared


def save_home_state(ctx):
    """Persist confirmed respawn/bed/chest anchors to STATE_PATH."""
    if not ctx.spawn_confirmed and ctx.bed_pos is None:
        return
    try:
        data = {}
        if os.path.exists(STATE_PATH):
            try:
                with open(STATE_PATH, 'r', encoding='utf-8') as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data[home_state_key()] = {
            'spawn_point': list(ctx.spawn_point) if ctx.spawn_point is not None else None,
            'bed_pos': list(ctx.bed_pos) if ctx.bed_pos is not None else None,
            'chest_pos': list(ctx.chest_pos) if ctx.chest_pos is not None else None,
            'spawn_confirmed': bool(ctx.spawn_confirmed),
            'updated_at': datetime.datetime.now().isoformat(),
        }
        tmp_path = STATE_PATH + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, indent=2)
        os.replace(tmp_path, STATE_PATH)
    except Exception as exc:
        ctx.logger.log(f'[home] failed to save state to {STATE_PATH}: {exc}')


def confirm_respawn_point(ctx, pos, reason, bed_coord=None, reset_anchors=False):
    """Record a verified respawn point (from post-death respawn or sleeping in
    a bed) and persist it so future logins keep the true home respawn."""
    if pos is None:
        return
    sp = (float(pos[0]), float(pos[1]), float(pos[2]))
    ctx.spawn_point = sp
    ctx.spawn_confirmed = True
    ctx.shared['spawn_point'] = sp
    ctx.shared['spawn_confirmed'] = True
    if reset_anchors:
        ctx.bed_pos = None
        ctx.chest_pos = None
        ctx.shared.pop('bed_pos', None)
        ctx.shared.pop('chest_pos', None)
        ctx.failed_beds.clear()
        ctx.failed_chests.clear()
    if bed_coord is not None:
        bc = (int(bed_coord[0]), int(bed_coord[1]), int(bed_coord[2]))
        ctx.bed_pos = bc
        ctx.shared['bed_pos'] = bc
        if ctx.chest_pos is not None and dist2d(
            ctx.chest_pos[0] + 0.5, ctx.chest_pos[2] + 0.5, bc[0] + 0.5, bc[2] + 0.5
        ) > 20.0:
            ctx.chest_pos = None
            ctx.shared.pop('chest_pos', None)
    ctx.logger.log(
        f'[home] confirmed respawn point ({reason}): spawn={fmt_pos(sp)} '
        f'bed={ctx.bed_pos} chest={ctx.chest_pos}'
    )
    save_home_state(ctx)


def main():
    logger = MissionLogger(LOG_PATH)
    logger.section(f'BradLumberjackV1 process start {datetime.datetime.now().isoformat()}')
    shared = load_home_state(logger)
    session = 0
    while True:
        session += 1
        try:
            run_bot(logger, session, shared)
        except Exception as exc:
            logger.log(f'[main] bot session error: {exc}\n{traceback.format_exc()}')
        logger.log(f'[main] reconnecting in {RECONNECT_DELAY:.0f} seconds...')
        time.sleep(RECONNECT_DELAY)


if __name__ == '__main__':
    main()




