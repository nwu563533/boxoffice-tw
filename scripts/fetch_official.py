"""抓國家影視聽中心的全國票房開放資料，存快照，算出每週票房。

官方這支 API 只給「2016 年至今每部片的累計」，沒有每週明細。
所以每週存一份快照，跟上一份相減，就是那一週每部片賣了多少。

用法：python3 scripts/fetch_official.py             抓資料、存快照、重算
      python3 scripts/fetch_official.py --offline   不抓資料，只用現有快照重算
      python3 scripts/fetch_official.py --strict    官方資料過期（超過 7 天沒更新）就以錯誤結束
      python3 scripts/fetch_official.py --skip-if-fresh --strict   備援排程：資料已是新的就跳過，否則抓，還是舊的就失敗
輸出：
  data/snapshots/YYYY-MM-DD.json   原始快照（檔名是資料截止的週日）
  data/national_cumulative.csv     最新一份快照的全部影片累計
  data/weekly_national.csv         相鄰快照相減得到的每週票房（含起日與天數，官方截止日不一定是週日）
"""
import argparse, csv, datetime, json, os, pathlib, re, ssl, sys, urllib.request

try:  # 本機 python.org 版沒帶系統憑證，有 certifi 就用它；GitHub Actions 上不需要
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CTX = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
SNAP = ROOT / 'data' / 'snapshots'
URL = 'https://boxofficetw.tfai.org.tw/OpenData/statistic/since2016'


def fetch():
    req = urllib.request.Request(URL, headers={'User-Agent': 'Mozilla/5.0 (boxoffice-tw portfolio)'})
    with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
        return json.load(r)


def key(x):
    return (x['Name'].strip(), x['ReleaseDate'][:10])


def merge(films):
    """把同一個 (片名, 上映日) 的資料先加總。

    官方資料裡有同名同日的不同筆（例如日本與美國的《怪物》，或同一部《雷神索爾：愛與雷霆》被登記成兩筆），
    只用 dict 存會留下其中一筆，相減就會算出幾億的假週票房或負數。先加總，前後兩週的總和才對得上。
    發行商、國別取累計金額最大的那一筆；院數取最大值。"""
    out = {}
    for x in films:
        k = key(x)
        amt = x['TotalAmounts'] or 0
        g = out.get(k)
        if g is None:
            out[k] = {'Name': k[0], 'ReleaseDate': k[1], 'Issue': x['Issue'], 'Country': x['Country'],
                      'TheaterCount': x['TheaterCount'] or 0, 'TotalTickets': x['TotalTickets'] or 0,
                      'TotalAmounts': amt, '_top': amt, 'n': 1}
            continue
        g['TotalTickets'] += x['TotalTickets'] or 0
        g['TotalAmounts'] += amt
        g['TheaterCount'] = max(g['TheaterCount'], x['TheaterCount'] or 0)
        g['n'] += 1
        if amt > g['_top']:
            g['_top'], g['Issue'], g['Country'] = amt, x['Issue'], x['Country']
    return out


def warn(msg):
    """GitHub Actions 上會變成黃色警告註記；本機就是一般輸出"""
    print(f'::warning::{msg}' if os.environ.get('GITHUB_ACTIONS') else f'警告：{msg}', flush=True)


def set_output(name, value):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
            f.write(f'{name}={value}\n')


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def norm(name):
    return re.sub(r'[\s：:・·\-－—()（）《》〈〉]', '', name or '')


def find_alias(k, x, gone):
    """官方有時會改片名或上映日（例如「神隱少女(日文版)」改成「神隱少女」、《罪後真相》上映日從 10-28 改成 10-18），
    新的那筆在上一份快照找不到，整個累計會被當成一週的票房。從「這一份快照裡不見了」的舊資料找出對應的那筆。"""
    same_name = [g for g in gone if norm(g[0]) == norm(k[0])]
    if len(same_name) == 1:
        return same_name[0]
    renamed = [g for g in gone if g[1] == k[1] and gone[g]['Issue'] == x['Issue']
               and (norm(g[0]) in norm(k[0]) or norm(k[0]) in norm(g[0]))]
    if len(renamed) == 1:
        return renamed[0]
    return None


def weekly_rows(snaps):
    """相鄰快照相減，得到每部片那一週的票房。

    - 同名同日的多筆先加總（merge）
    - 片名或上映日被官方改掉的，用 find_alias 對回舊資料
    - 某一週暫時從官方資料消失、之後又出現的片，跟最後一次出現時的累計相減
    - 相減是負數（官方修正資料）不當成正常資料：排除並記警告"""
    rows, bad = [], 0
    seen = {}  # 每部片最後一次出現時的累計
    first = load(snaps[0])
    prev_end = first['End'][:10]
    prev_keys = set()
    for k, x in merge(first['List']).items():
        seen[k] = x
        prev_keys.add(k)
    for b in snaps[1:]:
        db = load(b)
        cur = merge(db['List'])
        start = (datetime.date.fromisoformat(prev_end) + datetime.timedelta(days=1)).isoformat()
        end = db['End'][:10]
        days = (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days + 1
        year_ago = (datetime.date.fromisoformat(end) - datetime.timedelta(days=365)).isoformat()
        gone = {g: seen[g] for g in prev_keys - cur.keys()}
        for k, x in cur.items():
            p = seen.get(k)
            if p is None and gone:
                alias = find_alias(k, x, gone)
                if alias:
                    print(f'{b.stem}：《{alias[0]}》（{alias[1]}）在官方資料改成《{k[0]}》（{k[1]}），沿用舊的累計相減')
                    p = gone.pop(alias)
            t = x['TotalTickets'] - (p['TotalTickets'] if p else 0)
            m = x['TotalAmounts'] - (p['TotalAmounts'] if p else 0)
            if not (t or m):
                continue
            if t < 0 or m < 0:
                bad += 1
                warn(f'{b.stem}：《{k[0]}》（{k[1]}）週票房是負的（票數 {t}、金額 {round(m)}），官方可能修正過資料，已排除')
                continue
            if k[1] < year_ago and m > 10_000_000:
                warn(f'{b.stem}：上映超過一年的《{k[0]}》（{k[1]}）單週 {round(m):,} 元，請確認是重映還是官方資料有誤')
            rows.append([b.stem, start, days, x['Name'], x['ReleaseDate'], x['Issue'], x['TheaterCount'], t, round(m)])
        for g in gone:
            if gone[g]['TotalAmounts']:
                print(f'{b.stem}：《{g[0]}》（{g[1]}）這一份快照裡沒有，之後再出現會跟最後一次的累計相減')
        seen.update(cur)
        prev_keys = set(cur)
        prev_end = end
    return rows, bad


STALE_DAYS = 7


def snapshot_age(snaps):
    """最新快照的資料截止日離今天（台灣時間）幾天"""
    end = datetime.date.fromisoformat(load(snaps[-1])['End'][:10])
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    return end, (today - end).days


def check_fresh(snaps, strict):
    """官方沒更新時（最新資料截止日離今天超過 7 天）發警告；--strict 時讓程式失敗，GitHub 才會寄信"""
    end, age = snapshot_age(snaps)
    if end.weekday() != 6:
        warn(f'最新快照截止日 {end} 不是週日，這一週的天數不是 7 天')
    if age > STALE_DAYS:
        set_output('stale', 'true')
        msg = f'官方資料還停在 {end}（已經 {age} 天），可能還沒更新'
        if strict:
            print(f'::error::{msg}' if os.environ.get('GITHUB_ACTIONS') else f'錯誤：{msg}', flush=True)
            sys.exit(1)
        warn(msg)
    else:
        set_output('stale', 'false')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--offline', action='store_true', help='不抓官方資料，只用現有快照重算 CSV')
    ap.add_argument('--strict', action='store_true', help='官方資料過期時以錯誤結束')
    ap.add_argument('--skip-if-fresh', action='store_true', help='最新快照還沒過期就什麼都不做（備援排程用）')
    args = ap.parse_args()

    SNAP.mkdir(parents=True, exist_ok=True)
    if args.skip_if_fresh:
        snaps = sorted(SNAP.glob('*.json'))
        if snaps:
            end, age = snapshot_age(snaps)
            if age <= STALE_DAYS:
                print(f'最新快照 {end} 還是新的（{age} 天前），這次不抓')
                set_output('skip', 'true')
                return
        set_output('skip', 'false')
    if not args.offline:
        d = fetch()
        end = d['End'][:10]
        path = SNAP / f'{end}.json'
        if path.exists():
            print(f'{end} 的快照已經有了，不重存')
            set_output('new_snapshot', 'false')
        else:
            path.write_text(json.dumps(d, ensure_ascii=False), encoding='utf-8')
            print(f'存了新快照 {end}，{len(d["List"])} 部片')
            set_output('new_snapshot', 'true')

    snaps = sorted(SNAP.glob('*.json'))
    latest = load(snaps[-1])['List']
    cols = ['Name', 'ReleaseDate', 'Country', 'Issue', 'Produce', 'TheaterCount', 'TotalTickets', 'TotalAmounts']
    with open(ROOT / 'data' / 'national_cumulative.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['片名', '上映日', '國別', '發行商', '製作', '院數', '累計票數', '累計金額'])
        for x in sorted(latest, key=lambda x: x['ReleaseDate'], reverse=True):
            w.writerow([x[c] if c != 'ReleaseDate' else x[c][:10] for c in cols])

    rows, bad = weekly_rows(snaps)
    with open(ROOT / 'data' / 'weekly_national.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['週截止日', '週起日', '天數', '片名', '上映日', '發行商', '院數', '當週票數', '當週金額'])
        w.writerows(rows)
    print(f'快照 {len(snaps)} 份，算出 {len(rows)} 筆每週資料' + (f'，排除 {bad} 筆負數' if bad else ''))
    if not args.offline:
        check_fresh(snaps, args.strict)


if __name__ == '__main__':
    main()
