# -*- coding: utf-8 -*-
"""ロジックFBetシステム シミュレーション（修正版）

あみだくじ方式:
- 振り出しエリア(B-D列): 毎回1行下へ進む。勝ったら同時に1列右にもずれる
  → 3勝でE列到達（勝ちの位置は問わない）
- E列(利確ライン): 特殊ルール
"""
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

import random
import statistics

TABLE = [
    [200],
    [200, 400],
    [400, 400, 600],
    [600, 800, 600, 800],
    [1000, 1200, 1200, 800, 1000],
    [1600, 2000, 1800, 1600, 1000, 1200],
    [2600, 3200, 3000, 2400, 2000, 1200, 1400],
    [4200, 5200, 4800, 4000, 3000, 2400, 1400, 1600],
    [6800, 8400, 7800, 6400, 5000, 3600, 2800, 1600, 1800],
    [11000, 13600, 12600, 10400, 8000, 6000, 4200, 3200, 1800, 2000],
    [17800, 22000, 20400, 16800, 13000, 9600, 7000, 4800, 3600, 2000, 2200],
    [28800, 35600, 33000, 27200, 21000, 15600, 11200, 8000, 5400, 4000, 2200, 2400],
    [46600, 57600, 53400, 44000, 34000, 25200, 18200, 12800, 9000, 6000, 4400, 2400, 2600],
    [75400, 93200, 86400, 71200, 55000, 40800, 29400, 20800, 14400, 10000, 6600, 4800, 2600, 2800],
    [122000, 150800, 139800, 115200, 89000, 66000, 47600, 33600, 23400, 16000, 11000, 7200, 5200, 2800, 3000],
    [197400, 244000, 226200, 186400, 144000, 106800, 77000, 54400, 37800, 26000, 17600, 12000, 7800, 5600, 3000],
    [319400, 394800, 366000, 301600, 233000, 172800, 124600, 88000, 61200, 42000, 28600, 19200, 13000, 8400, 6000],
    [516800, 638800, 592200, 488000, 377000, 279600, 201600, 142400, 99000, 68000, 46200, 31200, 20800, 14000, 9000],
    [836200, 1033600, 958200, 789600, 610000, 452400, 326200, 230400, 160200, 110000, 74800, 50400, 33800, 22400, 15000],
    [1353000, 1672400, 1550400, 1277600, 987000, 732000, 527800, 372800, 259200, 178000, 121000, 81600, 54600, 36400, 24000],
    [2189200, 2706000, 2508600, 2067200, 1597000, 1184400, 854000, 603200, 419400, 288000, 195800, 132000, 88400, 58800, 39000],
    [3542200, 4378400, 4059000, 3344800, 2584000, 1916400, 1381800, 976000, 678600, 466000, 316800, 213600, 143000, 95200, 63000],
    [5731400, 7084400, 6567600, 5412000, 4181000, 3100800, 2235800, 1579200, 1098000, 754000, 512600, 345600, 231400, 154000, 102000],
    [9273600, 11462800, 10626600, 8756800, 6765000, 5017200, 3617600, 2555200, 1776600, 1220000, 829400, 559200, 374400, 249200, 165000],
    [15005000, 18547200, 17194200, 14168800, 10946000, 8118000, 5853400, 4134400, 2874600, 1974000, 1342000, 904800, 605800, 403200, 267000],
    [24278600, 30010000, 27820800, 22925600, 17711000, 13135200, 9471000, 6689600, 4651200, 3194000, 2171400, 1464000, 980200, 652400, 432000],
    [39283600, 48557200, 45015000, 37094400, 28657000, 21253200, 15324400, 10824000, 7525800, 5168000, 3513400, 2368800, 1586000, 1055600, 699000],
    [63562200, 78567200, 72835800, 60020000, 46368000, 34388400, 24795400, 17513600, 12177000, 8362000, 5684800, 3832800, 2566200, 1708000, 1131000],
]

E_COL = 3  # E列 = col index 3

def get_bet(row, col):
    if 0 <= row < len(TABLE) and 0 <= col < len(TABLE[row]):
        return TABLE[row][col]
    return None

def simulate(win_rate, num_bets, bankroll_init, seed=None):
    rng = random.Random(seed)
    bankroll = bankroll_init
    row, col = 0, 0  # 振り出し: B4 (row=0, col=0)
    wins = losses = 0
    max_bet = 0
    max_row = 0
    min_bankroll = bankroll
    cycles = 0
    busted = False
    bust_reason = ''

    in_e = False
    e_wins = e_losses = e_consec_losses = 0

    for i in range(num_bets):
        bet = get_bet(row, col)
        if bet is None:
            busted = True
            bust_reason = 'テーブル外'
            break
        if bet > bankroll:
            busted = True
            bust_reason = '資金不足'
            break
        max_bet = max(max_bet, bet)
        max_row = max(max_row, row)

        won = rng.random() < win_rate
        if won:
            bankroll += bet
            wins += 1
        else:
            bankroll -= bet
            losses += 1
        min_bankroll = min(min_bankroll, bankroll)
        if bankroll <= 0:
            busted = True
            bust_reason = '残高ゼロ'
            break

        # === 移動ロジック ===
        if not in_e and col < E_COL:
            # 振り出しエリア（B-D列）: あみだくじ方式
            # 毎回1行下へ。勝ったら同時に1列右へもずれる
            row += 1
            if won:
                col += 1
                if col >= E_COL:
                    # E列に到達 → 利確ライン開始
                    in_e = True
                    e_wins = e_losses = e_consec_losses = 0
        else:
            # 利確ライン（E列以降）
            in_e = True
            if won:
                e_wins += 1
                prev_consec = e_consec_losses
                e_consec_losses = 0

                if e_losses == 0:
                    # E列初回で勝ち → 振り出しに戻る
                    row, col, in_e = 0, 0, False
                    cycles += 1
                elif e_wins >= e_losses:
                    # 1勝1敗達成 → 振り出しに戻る
                    row, col, in_e = 0, 0, False
                    cycles += 1
                else:
                    # まだ負け越し中 → 上へ戻る
                    if prev_consec >= 4:
                        row = max(E_COL, row - 1)  # 4連敗以上後勝ち→1つ上
                    elif prev_consec >= 3:
                        row = max(E_COL, row - 2)  # 3連敗後勝ち→2つ上
                    else:
                        row = max(E_COL, row - 1)  # デフォルト→1つ上
                    col = E_COL
            else:
                e_losses += 1
                e_consec_losses += 1
                if e_consec_losses >= 2:
                    # 2連敗 → E列の一番上（row=3）に戻る
                    row = E_COL  # E列が始まる最小行
                    col = E_COL
                    e_consec_losses = 0
                else:
                    row += 1

    return {
        'profit': bankroll - bankroll_init,
        'bankroll': bankroll,
        'wins': wins, 'losses': losses,
        'max_bet': max_bet, 'max_row': max_row + 1,
        'min_bankroll': min_bankroll,
        'cycles': cycles, 'busted': busted,
        'bust_reason': bust_reason,
        'total_bets': wins + losses,
    }


# === トレース（動作確認） ===
print('=== 動作トレース例 ===')
print('勝率50%, 20BET, 資金10万円, seed=42')
rng = random.Random(42)
bankroll = 100000
row, col = 0, 0
in_e = False
e_wins = e_losses = e_consec_losses = 0

for i in range(20):
    bet = get_bet(row, col)
    if bet is None:
        print(f'  BET{i+1}: テーブル外 row={row} col={col}')
        break
    won = rng.random() < 0.50
    result = '勝' if won else '負'
    zone = 'E列' if in_e or col >= E_COL else f'振出(col={col})'
    print(f'  BET{i+1}: row={row+1} col={"BCDEFGHIJKLMNO"[col]} bet={bet:,} → {result}  [{zone}]  残高: {bankroll:,}→', end='')

    if won:
        bankroll += bet
    else:
        bankroll -= bet
    print(f'{bankroll:,}')

    # 移動（簡略版 - 詳細はsimulate()と同じ）
    if not in_e and col < E_COL:
        row += 1
        if won:
            col += 1
            if col >= E_COL:
                in_e = True
                e_wins = e_losses = e_consec_losses = 0
                print(f'    → E列到達!')
    else:
        in_e = True
        if won:
            e_wins += 1
            prev_consec = e_consec_losses
            e_consec_losses = 0
            if e_losses == 0 or e_wins >= e_losses:
                row, col, in_e = 0, 0, False
                print(f'    → 振り出しに戻る!')
                e_wins = e_losses = e_consec_losses = 0
            else:
                if prev_consec >= 4:
                    row = max(E_COL, row - 1)
                elif prev_consec >= 3:
                    row = max(E_COL, row - 2)
                else:
                    row = max(E_COL, row - 1)
                col = E_COL
        else:
            e_losses += 1
            e_consec_losses += 1
            if e_consec_losses >= 2:
                row = E_COL
                col = E_COL
                e_consec_losses = 0
                print(f'    → E列2連敗→E列最上部へリセット')
            else:
                row += 1

# === メインシミュレーション ===
print('\n' + '=' * 70)
print('ロジックFBetシステム 徹底検証（あみだくじ方式修正版）')
print('=' * 70)

TRIALS = 10000

for INIT in [100000, 500000]:
    print(f'\n{"=" * 70}')
    print(f'初期資金: {INIT:,}円')
    print(f'{"=" * 70}')

    for wr in [0.50, 0.48, 0.45, 0.42, 0.40]:
        for BETS in [200, 1000]:
            profits = []
            bust_count = 0
            bust_types = {}
            max_bets_list = []
            max_rows_list = []
            cycles_list = []
            actual_bets = []

            for t in range(TRIALS):
                r = simulate(wr, BETS, INIT, seed=t)
                profits.append(r['profit'])
                actual_bets.append(r['total_bets'])
                if r['busted']:
                    bust_count += 1
                    bust_types[r['bust_reason']] = bust_types.get(r['bust_reason'], 0) + 1
                max_bets_list.append(r['max_bet'])
                max_rows_list.append(r['max_row'])
                cycles_list.append(r['cycles'])

            avg_p = statistics.mean(profits)
            med_p = statistics.median(profits)
            bust_pct = bust_count / TRIALS * 100
            win_sess = sum(1 for p in profits if p > 0) / TRIALS * 100
            p5 = sorted(profits)[int(TRIALS * 0.05)]
            avg_maxbet = statistics.mean(max_bets_list)
            max_maxbet = max(max_bets_list)
            avg_maxrow = statistics.mean(max_rows_list)
            avg_cyc = statistics.mean(cycles_list)
            avg_bets_done = statistics.mean(actual_bets)

            print(f'\n  勝率{wr*100:.0f}% / {BETS}BET')
            print(f'    損益: 平均{avg_p:+,.0f} 中央値{med_p:+,.0f}')
            print(f'    勝ちセッション: {win_sess:.1f}% / 破産: {bust_pct:.1f}% {bust_types}')
            print(f'    BET消化: {avg_bets_done:.0f}/{BETS} / サイクル: {avg_cyc:.1f}回')
            print(f'    最大BET: 平均{avg_maxbet:,.0f} / 最大{max_maxbet:,}')
            print(f'    最深行: {avg_maxrow:.1f} / 5%worst: {p5:+,}')
