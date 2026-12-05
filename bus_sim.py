#!/usr/bin/env python3
"""
bus_sim.py — 前乗り・後ろ降りのバス車内混雑シミュレーション（プロトタイプ）

モデルの簡略化（README 参照）:
- セルオートマトン。1セル 0.4m、1ティック 0.5 秒（歩行 0.8m/s 相当）
- 車内は幅3セル（壁側座席 y=0 / 通路 y=1 / ドア側 y=2）× 長さ26セル
- 協力乗客: 奥へ進む・ポケットに寄る/体を縮める（通過が速い）・リュックは前に抱える
- 非協力乗客: 入口近くの最初の空きに止まる・体を縮めない（通過が遅い）
- 運賃: 前乗り先払い。ドアを入った位置で支払う。運賃箱は1つなので支払いは直列。
  IC 4ティック(2.0秒)/現金 9ティック(4.5秒)
  （SIP 報告書の実測 IC 2.02秒・現金 4.64秒（前乗り後ろ降りの京成バス小55）を丸めた値）
- dwell = ドア開放→「降車完了」と「最終乗客の支払い完了」の遅いほう
- すり抜け: 塞がれた状態が K ティック続くと、相手の向こう側の空きセルに抜ける
  （相手は動かない。着陸先が無ければ通れない = 通路が完全に詰まった状態）
"""

import json
import random
import sys
import os
from collections import deque

TICK_SEC = 0.5
CELL_M = 0.4
WIDTH, HEIGHT = 26, 5

# ---- レイアウト（都バスのノンステップバスを参考にした幅5セルモデル）----
# y=0: 運転席側（右側）/ y=2: 中央通路 / y=4: 扉側（左側・ドアがある）
#
# 出典（いずれもファン資料・メディアだが実車取材ベース）:
# - 都営バス G825 系(MP38エアロスター): 中扉以降は運転席側が 1-1-2-2（前2列一人掛け）、
#   扉側は 2-2-2-2（すべて二人掛け）  [ぶっぴぃブログ]
# - WEB CARTOP: 中扉以降は両側4列ずつ、運転席側の前2列がシングル、最後部は中央を除き4席
# - 都営バス資料館(B代): 優先席は前向き座席、座席定員22人程度
#
# x方向のゾーン:
#   x=1-2   前ドア
#   x=3-7   優先席エリア（運転席側3席・扉側2席）＋開放スペース
#   x=8-13  ノンステップ開放エリア（立ちスペース）
#   x=14-15 中（後）ドア＋車椅子スペース
#   x=16-23 後部座席エリア: 4列（x=16,18,20,22）。x16,18は運転席側一人掛け（y0のみ座席、
#           y1は開放床）、x20,22は運転席側二人掛け(y0,y1)。扉側は4列すべて二人掛け(y3,y4)
#   x=24    最後部ベンチ: y0,y1,y3,y4 座席・中央 y2 は座れない（壁扱い）
def build_layout():
    grid = {}
    for x in range(WIDTH):
        for y in range(HEIGHT):
            grid[(x, y)] = "W"

    # 中央通路（x=1-24 連続）
    for x in range(1, 25):
        grid[(x, 2)] = "A"

    # 前ドア
    grid[(1, 4)] = "D"; grid[(2, 4)] = "D"

    # 前部開放スペース x=1-13（ドア・優先席・通路以外）
    for x in range(1, 14):
        for y in (0, 1, 3, 4):
            grid[(x, y)] = "P"

    # 優先席（U）: 運転席側 x=4-6、扉側 x=4-5
    for x in range(4, 7):
        grid[(x, 0)] = "U"
    for x in range(4, 6):
        grid[(x, 4)] = "U"

    # 中（後）ドア
    grid[(14, 4)] = "D"; grid[(15, 4)] = "D"
    # ドア周辺・車椅子スペース x=14-15 は開放
    for x in (14, 15):
        for y in (0, 1, 3):
            grid[(x, y)] = "P"
    grid[(14, 2)] = "A"; grid[(15, 2)] = "A"

    # 後部座席エリア x=16-24
    for x in range(16, 25):
        for y in (0, 1, 3, 4):
            grid[(x, y)] = "W"   # 一旦壁で埋め、座席・床を配置
    # 座席列（ピッチ2セル）: x=16,18,20,22
    for x in (16, 18, 20, 22):
        # 扉側はすべて二人掛け（y3,y4 が座席）
        grid[(x, 3)] = "S"; grid[(x, 4)] = "S"
        if x in (16, 18):
            # 運転席側 一人掛け: y0 だけ座席、y1 は開放床
            grid[(x, 0)] = "S"
            grid[(x, 1)] = "P"
        else:
            # 運転席側 二人掛け
            grid[(x, 0)] = "S"; grid[(x, 1)] = "S"
    # 座席以外の床はすべて開いている（座った人の膝の前も人は通れる。
    # これを壁にするとシャッフル余地がなくデッドロックする）
    for x in range(16, 25):
        for y in (0, 1, 3, 4):
            if grid[(x, y)] == "W":
                grid[(x, y)] = "P"
    # 最後部ベンチ x=24: 両側2席ずつ（中央は座れない）
    grid[(24, 0)] = "S"; grid[(24, 1)] = "S"
    grid[(24, 3)] = "S"; grid[(24, 4)] = "S"
    grid[(24, 2)] = "W"
    return grid

GRID = build_layout()
SEAT_CELLS = sorted([c for c, t in GRID.items() if t == "S"])
PRIORITY_CELLS = sorted([c for c, t in GRID.items() if t == "U"])
POCKET_CELLS = sorted([c for c, t in GRID.items() if t == "P"])
AISLE_CELLS = [c for c, t in sorted(GRID.items()) if t == "A"]
FRONT_DOOR_CELLS = [(1, 4), (2, 4)]
REAR_DOOR_CELLS = [(14, 4), (15, 4)]


def cell_type(c):
    return GRID.get(c, "W")


def neighbors(c):
    x, y = c
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        n = (x + dx, y + dy)
        if n in GRID and GRID[n] != "W":
            yield n


def bfs_path(start, goal, occupied):
    """start→goal の最小コスト経路の次の1歩。occupied は goal 以外通れない。
    空いている座席セルはコスト5で通過できる（窓側席への入れ替わり等には使うが、
    普段はコスト1の通路・床を選ぶ）。人が座っているセルは occupied なので通れない。
    到達不能なら None。"""
    if start == goal:
        return None
    import heapq
    def cost(c):
        return 5 if cell_type(c) in ("S", "U") else 1
    dist = {start: 0}
    prev = {start: None}
    pq = [(0, start)]
    while pq:
        d, cur = heapq.heappop(pq)
        if cur == goal:
            break
        if d > dist.get(cur, 1e9):
            continue
        for n in neighbors(cur):
            if n in prev:
                continue
            if n != goal and n in occupied:
                continue
            nd = d + cost(n)
            if nd < dist.get(n, 1e9):
                dist[n] = nd
                prev[n] = cur
                heapq.heappush(pq, (nd, n))
    if goal not in prev:
        return None
    cur = goal
    while prev.get(cur) != start and prev.get(cur) is not None:
        cur = prev[cur]
    if prev.get(cur) is None and cur != start:
        return None
    return cur


class Passenger:
    _ids = 0

    def __init__(self, coop, backpack, pay_ticks, board_stop, alight_stop):
        self.id = Passenger._ids
        Passenger._ids += 1
        self.coop = coop
        self.backpack = backpack
        self.pay_ticks = pay_ticks
        self.board_stop = board_stop
        self.alight_stop = alight_stop
        self.pos = None
        self.state = "outside"  # outside/queue/paying/to_target/seated/standing/alighting/exited
        self.target = None
        self.paid = 0
        self.squeeze_progress = 0
        self.last_move_tick = -999
        self.paid_tick = None
        self.settled_tick = None
        self.exited_tick = None
        self.entered_tick = None


class BusSim:
    def __init__(self, seed=0, coop_ratio=0.5, backpack_ratio=0.5, cash_ratio=0.1,
                 stops=None, dwell_schedule_ticks=40, log_frames=True):
        self.rng = random.Random(seed)
        self.seed = seed
        self.coop_ratio = coop_ratio
        self.backpack_ratio = backpack_ratio
        self.cash_ratio = cash_ratio
        self.dwell_schedule = dwell_schedule_ticks
        self.log_frames = log_frames
        self.tick = 0
        self.passengers = []
        self.occ = {}
        self.frames = []
        self.squeeze_count = 0
        self.yield_count = 0
        self.stop_results = []
        self.active_queue = []
        self.stops = stops or [
            {"board": 12, "alight": 0},
            {"board": 25, "alight": 4},
            {"board": 18, "alight": 15},
            {"board": 5,  "alight": 22},
        ]
        self._make_demand()

    def _make_demand(self):
        self.queues = {}
        all_boarders = []
        for si, st in enumerate(self.stops):
            qs = []
            for _ in range(st["board"]):
                coop = self.rng.random() < self.coop_ratio
                bp = self.rng.random() < self.backpack_ratio
                cash = self.rng.random() < self.cash_ratio
                pay = 9 if cash else 4
                qs.append(Passenger(coop, bp, pay, si, None))
            self.queues[si] = qs
            all_boarders.extend(qs)
        for si, st in enumerate(self.stops):
            candidates = [p for p in all_boarders if p.board_stop < si and p.alight_stop is None]
            self.rng.shuffle(candidates)
            for p in candidates[:st["alight"]]:
                p.alight_stop = si
        for p in all_boarders:
            if p.alight_stop is None:
                p.alight_stop = len(self.stops)
        self.all_boarders = all_boarders
        self.passengers = list(all_boarders)

    def occupied(self):
        return set(self.occ.keys())

    def free_target_cells(self):
        occ = self.occupied()
        seats = [c for c in SEAT_CELLS if c not in occ]
        prio = [c for c in PRIORITY_CELLS if c not in occ]
        pockets = [c for c in POCKET_CELLS if c not in occ]
        aisle = [c for c in AISLE_CELLS if c not in occ]
        return seats, prio, pockets, aisle

    def choose_target(self, p):
        """行き先の選択。共通: 空いていればまず普通の座席に座る。優先席は他が無いとき。
        協力: 奥のほうを選ぶ。非協力: 入口に近いほうを選ぶ"""
        seats, prio, pockets, aisle = self.free_target_cells()
        reserved = {q.target for q in self.passengers
                    if q is not p and q.state == "to_target" and q.target is not None}
        seats = [c for c in seats if c not in reserved]
        prio = [c for c in prio if c not in reserved]
        pockets = [c for c in pockets if c not in reserved]
        aisle = [c for c in aisle if c not in reserved]

        def nearest(cands):
            # 入口 (2,4) からの距離。通路のど真ん中に立つのは避けるので+1.5
            def score(c):
                d = abs(c[0] - 2) + abs(c[1] - 4)
                if cell_type(c) == "A":
                    d += 1.5
                return d
            return min(cands, key=score)

        def deepest(cands):
            best_x = max(c[0] for c in cands)
            deep = [c for c in cands if c[0] == best_x]
            deep.sort(key=lambda c: 0 if cell_type(c) in ("S", "U") else 1)
            return deep[0]

        pick = deepest if p.coop else nearest
        # 普通席 > 優先席 > 立ちスペース の順で選ぶ
        for cands in (seats, prio, pockets + aisle):
            if cands:
                return pick(cands)
        return None

    # ---- 1停留所 ----
    def run_stop(self, si):
        stop = self.stops[si]
        tick0 = self.tick
        onboard = [p for p in self.passengers if p.pos is not None and p.state in ("seated", "standing")]
        alighters = [p for p in onboard if p.alight_stop == si]
        for p in alighters:
            p.state = "alighting"
        self.active_queue = list(self.queues[si])
        for p in self.active_queue:
            p.state = "queue"
        boarders = list(self.active_queue)
        dwell_end_tick = None
        settle_tick = None
        max_ticks = 600

        while self.tick - tick0 < max_ticks:
            self.step()
            if self.log_frames:
                self.record_frame(si)
            self.tick += 1

            alight_done = all(p.state == "exited" for p in alighters)
            board_done = (not self.active_queue) and all(
                p.paid_tick is not None for p in boarders)
            movers = [p for p in self.passengers
                      if p.pos is not None and p.state in ("paying", "to_target", "alighting")]

            if dwell_end_tick is None and alight_done and board_done:
                dwell_end_tick = self.tick
            if alight_done and board_done and not movers:
                settle_tick = self.tick
                break
            # ドアが閉められる（乗降完了）ならバスは発車する。
            # 車内でまだ移動中の乗客はマージン後にその場で立ち止まる
            if dwell_end_tick is not None and self.tick - dwell_end_tick >= 25:
                for p in self.passengers:
                    if p.state == "to_target" and p.pos is not None:
                        p.state = "standing"
                        p.settled_tick = self.tick
                settle_tick = self.tick
                break

        dwell_ticks = (dwell_end_tick - tick0) if dwell_end_tick is not None else (self.tick - tick0)
        res = {
            "stop": si,
            "dwell_ticks": dwell_ticks,
            "dwell_sec": round(dwell_ticks * TICK_SEC, 1),
            "excess_sec": round(max(0, dwell_ticks - self.dwell_schedule) * TICK_SEC, 1),
            "settle_ticks": (settle_tick - tick0) if settle_tick else None,
            "board": stop["board"],
            "alight": len(alighters),
        }
        self.stop_results.append(res)
        return res

    def step(self):
        movable = [p for p in self.passengers
                   if p.state in ("queue", "paying", "to_target", "alighting")]
        self.rng.shuffle(movable)
        for p in movable:
            self.step_passenger(p)

    def step_passenger(self, p):
        st = p.state
        if st == "queue":
            self.try_enter_bus(p)
            return
        if st == "paying":
            p.paid += 1
            if p.paid >= p.pay_ticks:
                p.state = "to_target"
                p.paid_tick = self.tick
                p.target = self.choose_target(p)
                if p.target is None:
                    p.target = p.pos  # 行き先なし: その場に立つ
            return
        if st in ("to_target", "alighting"):
            if st == "to_target":
                # 目標セルが他人に取られたら選び直す
                if p.target != p.pos and p.target in self.occupied():
                    p.target = self.choose_target(p) or p.pos
            goal = self.goal_of(p)
            if goal is None or p.pos == goal:
                self.arrive(p)
                return
            occ = self.occupied()
            occ.discard(p.pos)
            # 経路は静的な障害に対して引き、途中の人とは動的に相互作用する。
            # 着席している人は動かせないので静的障害物とみなす。
            # 立ち客・移動中の人は押し込み/すり抜けで対処するため経路には入れない
            seated_occ = {q.pos for q in self.passengers
                          if q.state == "seated" and q.pos is not None}
            nxt = bfs_path(p.pos, goal, seated_occ)
            if nxt is None:
                self.try_squeeze_forward(p, goal)
                return
            if nxt in occ:
                blocker = self.occ.get(nxt)
                if blocker is not None and blocker is not p:
                    self.interact_block(p, blocker, goal)
                return
            self.move_to(p, nxt)
            p.squeeze_progress = 0

    def goal_of(self, p):
        if p.state == "to_target":
            return p.target
        if p.state == "alighting":
            if p.pos in REAR_DOOR_CELLS:
                return p.pos
            return min(REAR_DOOR_CELLS, key=lambda c: abs(c[0] - p.pos[0]))
        return None

    def arrive(self, p):
        if p.state == "to_target":
            if p.pos == p.target:
                p.state = "seated" if cell_type(p.pos) in ("S", "U") else "standing"
                p.settled_tick = self.tick
        elif p.state == "alighting" and p.pos in REAR_DOOR_CELLS:
            p.state = "exited"
            p.exited_tick = self.tick
            if p.pos in self.occ and self.occ[p.pos] is p:
                del self.occ[p.pos]
            p.pos = None

    def move_to(self, p, cell):
        if p.pos is not None and self.occ.get(p.pos) is p:
            del self.occ[p.pos]
        p.pos = cell
        self.occ[cell] = p
        p.last_move_tick = self.tick

    def interact_block(self, mover, blocker, goal):
        """mover の次の1歩を blocker が塞いでいる。
        - 支払中の人は動かせない（数ティックで終わるので待つ）
        - 移動中で最近動いた相手にはついていく（待つ）
        - 停滞している相手: 協力的ならポケットに寄る。それ以外はすり抜け"""
        if blocker.state == "paying":
            return
        if blocker.state == "seated":
            # 座っている人を通り越す必要がある（窓側席からの降車等）。
            # 現実では座っている人が立ち上がって通してくれる:
            # 隣の空き床があればそこに立って移り、席を空ける。
            # 満員のバスでは座り直さないことが多いので standing のままにする簡略化
            for n in neighbors(blocker.pos):
                if n not in self.occupied() and n != mover.pos and cell_type(n) in ("A", "P"):
                    self.move_to(blocker, n)
                    blocker.state = "standing"
                    self.yield_count += 1
                    return
            return  # どこにも立てない満員状態では動けない
        moving = blocker.state in ("to_target", "alighting")
        if moving and (self.tick - blocker.last_move_tick) < 4:
            # 同じ方向へ進んでいる相手にはついていく（待つ）。
            # 逆向き（正面衝突）や進捗のない相手はすり抜け対象
            bgoal = self.goal_of(blocker)
            if bgoal is not None:
                mdir = (1 if goal[0] > mover.pos[0] else -1) if goal[0] != mover.pos[0] else 0
                bdir = (1 if bgoal[0] > blocker.pos[0] else -1) if bgoal[0] != blocker.pos[0] else 0
                if mdir != 0 and bdir == mdir:
                    return  # 前を行く人についていく
            elif (self.tick - blocker.last_move_tick) < 4:
                return
        # 協力的な blocker: 隣の空き（ポケット or 進行方向の通路）へ即座に寄る
        if blocker.coop and blocker.state in ("standing", "to_target"):
            dx = 1 if goal[0] > mover.pos[0] else -1 if goal[0] < mover.pos[0] else 0
            options = []
            for n in neighbors(blocker.pos):
                if n in self.occupied() or n == mover.pos:
                    continue
                if cell_type(n) not in ("A", "P"):
                    continue
                forward = (n[0] - blocker.pos[0]) == dx and dx != 0
                options.append((0 if cell_type(n) == "P" else 1, 0 if forward else 1, n))
            if options:
                options.sort()
                self.move_to(blocker, options[0][2])
                self.yield_count += 1
                return
        # すり抜け: K ティックかけて相手の向こう側へ抜ける。
        # 着陸先が無い（完全に詰まっている）ときは圧力が伝播し、
        # 相手が1セル奥へ押し込まれる（非協力的な人も押されればずれる）
        cost = self.squeeze_cost(mover, blocker)
        mover.squeeze_progress += 1
        if mover.squeeze_progress >= cost:
            land = self.squeeze_landing(mover, blocker, goal)
            if land is not None:
                self.move_to(mover, land)
                mover.squeeze_progress = 0
                self.squeeze_count += 1
            else:
                shoved = self.shove(mover, blocker)
                if shoved:
                    mover.squeeze_progress = cost - 1  # 圧力をかけ続ける
                    self.squeeze_count += 1

    def shove(self, mover, blocker):
        """blocker を mover の進行方向へ1セル押し込む。
        先が人なら連鎖的に押し込む（圧力が人群を伝播する）。
        支払中・降車中の人は押せない。深さ制限あり"""
        dx = blocker.pos[0] - mover.pos[0]
        if dx == 0:
            dx = 1 if mover.pos[0] < WIDTH // 2 else -1
        dx = 1 if dx > 0 else -1
        moved = []

        def try_displace(person, depth):
            if depth > 12:
                return False
            cand = (person.pos[0] + dx, person.pos[1])
            cands = []
            if cand in GRID and cell_type(cand) in ("A", "P"):
                cands.append(cand)
            # 前が無理なら横の空きにずれる（圧力の横方向伝播）
            for n in neighbors(person.pos):
                if n == cand or cell_type(n) not in ("A", "P"):
                    continue
                cands.append(n)
            for c in cands:
                if c in self.occupied():
                    nxt = self.occ[c]
                    if nxt.state in ("paying", "alighting", "seated"):
                        continue
                    if not try_displace(nxt, depth + 1):
                        continue
                self.move_to(person, c)
                moved.append(person.id)
                return True
            return False

        return try_displace(blocker, 0)

    def squeeze_cost(self, mover, blocker):
        """すり抜けにかかるティック数。協力的な相手は体を縮めるので速い。
        リュックを背負ったまま（非協力）だとさらに遅い。前に抱えれば増えない"""
        if blocker.coop:
            base = 1           # 体を縮めてくれる
        else:
            base = 3           # 動かない人を押し通る
        if blocker.backpack and not blocker.coop:
            base += 2          # 背中のリュックが壁になる
        return base

    def squeeze_landing(self, mover, blocker, goal):
        """blocker の向こう側に出られるセルを探す。直進方向を優先し、
        なければ blocker に隣接する空きセルでゴールに近いもの（斜めに抜ける）"""
        dx = blocker.pos[0] - mover.pos[0]
        dy = blocker.pos[1] - mover.pos[1]
        straight = (blocker.pos[0] + dx, blocker.pos[1] + dy)

        def ok(c):
            return (c in GRID and cell_type(c) in ("A", "P", "D", "S", "U")
                    and c not in self.occupied() and c != mover.pos)
        if ok(straight):
            return straight
        cands = [n for n in neighbors(blocker.pos) if ok(n)]
        if not cands:
            return None
        cands.sort(key=lambda c: abs(c[0] - goal[0]) + abs(c[1] - goal[1]))
        return cands[0]

    def try_squeeze_forward(self, p, goal):
        x, y = p.pos
        gx, gy = goal
        dx = 1 if gx > x else -1 if gx < x else 0
        if dx == 0:
            return
        forward = (x + dx, y)
        blocker = self.occ.get(forward)
        if blocker and blocker is not p:
            self.interact_block(p, blocker, goal)

    def try_enter_bus(self, p):
        waiting = [q for q in self.active_queue if q.state == "queue"]
        if not waiting or waiting[0] is not p:
            return
        # 運賃箱は1つ。支払中の人がいる間は車外で待つ
        if any(q.state == "paying" for q in self.passengers):
            return
        for dc in FRONT_DOOR_CELLS:
            if dc not in self.occupied():
                self.move_to(p, dc)
                p.state = "paying"
                p.paid = 0
                p.entered_tick = self.tick
                self.active_queue.remove(p)
                return

    def record_frame(self, si):
        people = []
        for p in self.passengers:
            if p.pos is None and p.state != "queue":
                continue
            people.append({
                "id": p.id,
                "pos": list(p.pos) if p.pos else None,
                "state": p.state,
                "coop": p.coop, "bp": p.backpack,
            })
        self.frames.append({
            "tick": self.tick, "stop": si,
            "waiting": sum(1 for q in self.active_queue if q.state == "queue"),
            "people": people,
        })

    def run(self):
        for si in range(len(self.stops)):
            self.run_stop(si)
        return self.summary()

    def summary(self):
        return {
            "coop_ratio": self.coop_ratio,
            "seed": self.seed,
            "stops": self.stop_results,
            "total_dwell_sec": round(sum(r["dwell_sec"] for r in self.stop_results), 1),
            "total_excess_sec": round(sum(r["excess_sec"] for r in self.stop_results), 1),
            "squeezes": self.squeeze_count,
            "yields": self.yield_count,
            "passengers": len(self.all_boarders),
        }


def run_sweep(out_path, seeds=range(20), ratios=(0.0, 0.25, 0.5, 0.75, 1.0), **kw):
    rows = []
    for ratio in ratios:
        for seed in seeds:
            Passenger._ids = 0
            sim = BusSim(seed=seed, coop_ratio=ratio, log_frames=False, **kw)
            s = sim.run()
            rows.append({
                "ratio": ratio, "seed": seed,
                "total_dwell_sec": s["total_dwell_sec"],
                "total_excess_sec": s["total_excess_sec"],
                "squeezes": s["squeezes"], "yields": s["yields"],
                "stops": [{"dwell_sec": r["dwell_sec"], "excess_sec": r["excess_sec"]} for r in s["stops"]],
            })
            print(f"ratio={ratio} seed={seed} dwell={s['total_dwell_sec']:.0f}s excess={s['total_excess_sec']:.0f}s sq={s['squeezes']} yd={s['yields']}", file=sys.stderr)
    with open(out_path, "w") as f:
        json.dump(rows, f)
    return rows


def run_showcase(out_path, seed=0, ratio=0.5, **kw):
    Passenger._ids = 0
    sim = BusSim(seed=seed, coop_ratio=ratio, log_frames=True, **kw)
    s = sim.run()
    data = {
        "meta": {
            "coop_ratio": ratio, "seed": seed,
            "tick_sec": TICK_SEC, "cell_m": CELL_M,
            "width": WIDTH, "height": HEIGHT,
            "layout": {f"{x},{y}": t for (x, y), t in GRID.items()},
            "front_door": [list(c) for c in FRONT_DOOR_CELLS],
            "rear_door": [list(c) for c in REAR_DOOR_CELLS],
        },
        "summary": s,
        "frames": sim.frames,
    }
    with open(out_path, "w") as f:
        json.dump(data, f)
    return data


if __name__ == "__main__":
    os.makedirs("output", exist_ok=True)
    mode = sys.argv[1] if len(sys.argv) > 1 else "showcase"
    if mode == "showcase":
        ratio = float(sys.argv[2]) if len(sys.argv) > 2 else 0.5
        seed = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        run_showcase(f"output/run_r{int(ratio*100)}_s{seed}.json", seed=seed, ratio=ratio)
        print(f"showcase written (ratio={ratio} seed={seed})")
    elif mode == "sweep":
        run_sweep("output/sweep.json")
        print("sweep written")
