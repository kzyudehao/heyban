#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
登录 heyban.cn，创建示例项目 / 看板 / 列表 / 任务卡片，并截取真实产品界面。

凭据只从 config/heyban.auth.json 读取（不进命令行、不进对话、不写进内容包）。
运行状态存在 config/heyban-demo.json，重复运行不会重复建数据（幂等）。

用法:
    python3 heyban/scripts/capture_real.py --list-industries  # 只列出行业示例看板（不登录）
    python3 heyban/scripts/capture_real.py --probe           # 只登录并探测 UI
    python3 heyban/scripts/capture_real.py                   # 完整流程：建默认数据 + 截图到 assets/real/
    python3 heyban/scripts/capture_real.py --refresh         # 只重新截图，不改动线上数据
    python3 heyban/scripts/capture_real.py --industry hr     # 用行政人事示例看板建数据 + 截图到 assets/real/hr/
    python3 heyban/scripts/capture_real.py --date 2026-11-20  # 按当天文案建看板/卡片 + 截图到 output/<date>/shots/

--date 模式的列名/卡片/详情全部来自当天 pack.json 的 video_story，每天一块新看板，
状态文件 config/heyban-daily-<date>.json 幂等；不删除线上数据。
行业示例数据统一来自 config/industry-boards.json（见 scripts/industry_boards.py）。
带 --industry 时，状态文件为 config/heyban-demo-<id>.json、截图目录为 assets/real/<id>/，
互不覆盖；不带时保持原有的默认看板与 assets/real/ 行为。
注意：--industry 会在 heyban.cn 账号里创建项目 / 看板 / 卡片，需要凭据，默认不执行。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import industry_boards as boards  # noqa: E402  行业示例看板配置库

ROOT = Path(__file__).resolve().parent.parent
AUTH = ROOT / "config" / "heyban.auth.json"
STATE = ROOT / "config" / "heyban-demo.json"
REAL = ROOT / "assets" / "real"
PROBE_DIR = ROOT / "output" / "_probe"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
BASE = "https://heyban.cn/"

# 截图视口：1200x750 能完整容纳 4 列看板，2x 输出高清图
VIEWPORT = {"width": 1200, "height": 750}
SCALE = 2

# 按列名实时找到该列的加卡按钮并点击。不能用 Playwright 的 nth(索引) 或 filter(has=...)
# 跨多次新增复用 locator：卡片增删会重排列 DOM，第二张起就会定位失效。
CLICK_ADD_CARD = """(name) => {
  const cols = [...document.querySelectorAll('div[class*="listBox"]')];
  const c = cols.find(x => {
    const h = x.querySelector('[class*="headerNameText"]');
    return h && h.innerText.includes(name);
  });
  const b = c && c.querySelector('button[class*="addCardButton"]');
  if (!b) return false;
  b.click();
  return true;
}"""

# ---------------------------------------------------------------- 示例数据
# 不带 --industry 时沿用原来的默认示例看板，保证既有 assets/real/ 与运行状态不受影响。
# 带 --industry 时由 apply_industry() 用 config/industry-boards.json 覆盖本字典。
DEMO = {
    "project": "这周的工作",
    "board": "本周任务",
    # 前三列由默认 Todo/Doing/Done 改名；第四列新增
    "lists": ["今天要做", "正在做", "等回复", "已完成"],
    "cards": {
        "今天要做": ["写周报", "约客户喝茶", "买猫粮", "改完Q4复盘PPT"],
        "正在做": ["整理会议纪要", "投简历版作品集"],
        "等回复": ["等设计给封面图", "报销单审批"],
        "已完成": ["交上月报销单", "预约体检"],
    },
    # 需要彩色标签 + 截止日期的卡片（其余保持纯标题，更像真实随手记的看板）
    "decorate": [
        {"title": "写周报", "tag": "工作", "offset": 1},
        {"title": "约客户喝茶", "tag": "沟通", "offset": 2},
        {"title": "买猫粮", "tag": "生活", "offset": 0},
        {"title": "改完Q4复盘PPT", "tag": "工作", "offset": 3},
        {"title": "整理会议纪要", "tag": "工作", "offset": 0},
        {"title": "等设计给封面图", "tag": "沟通", "offset": 1},
    ],
    "tags": ["工作", "沟通", "生活"],
    "detail_title": "写周报",
}


def apply_industry(iid: str) -> dict:
    """按行业切换 DEMO / 状态文件 / 截图目录。会在 heyban.cn 上建数据，故只在显式指定时调用。"""
    global STATE, REAL, DEMO
    doc = boards.load()
    issues = boards.validate(doc)
    if issues:
        raise SystemExit("行业示例看板配置校验未通过：\n  " + "\n  ".join(issues[:8]))
    if iid not in doc["industries"]:
        raise SystemExit(f"未知行业 {iid}，可用：{', '.join(doc['industries'])}")
    demo = boards.as_capture_demo(doc, iid)
    DEMO.clear()
    DEMO.update(demo)
    DEMO["detail"] = doc["industries"][iid]["detail"]  # 主卡详情字段，供 enrich_detail 使用
    STATE = ROOT / "config" / f"heyban-demo-{iid}.json"
    REAL = ROOT / "assets" / "real" / iid
    log(f"行业示例看板：{demo['industry_name']} [{iid}] · {DEMO['project']} / {DEMO['board']}")
    log(f"  状态 {STATE.name}　截图目录 assets/real/{iid}/　（将创建 {sum(len(v) for v in DEMO['cards'].values())} 张卡）")
    return doc


def apply_daily(day: str) -> dict:
    """按当天 pack.json 的 video_story 在 heyban.cn 建当日看板/卡片，截图到 output/<day>/shots/。

    与 --industry 的固定行业模板不同：列名、卡片、详情卡 100% 来自当天文案，
    所以每天的 02/03 上半部都是当天内容在真实产品界面里的样子。
    项目名固定（复用同一项目），看板名带日期（每天一块），state 按日期独立且幂等。
    """
    global STATE, REAL, DEMO
    import daily_board_shots as dbs

    pack_path = ROOT / "output" / day / "pack.json"
    if not pack_path.exists():
        raise SystemExit(f"缺少 {pack_path}")
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    vs = pack.get("video_story") or {}
    cols = [str(c) for c in (vs.get("columns") or []) if str(c).strip()]
    all_cards = [c for c in (vs.get("cards") or []) if c.get("column") in cols]
    if len(cols) < 2 or not all_cards:
        raise SystemExit("pack.json 缺少可用的 video_story.columns / cards，无法建当日看板")

    copy = vs.get("copy") or {}
    team = (pack.get("industry") or "") not in ("", "personal")
    detail = dbs.pick_detail(vs, team)

    # 每张卡只建一次，每列最多 4 张，控制线上写入量；详情卡只在它自己那一列。
    bucket: dict[str, list[str]] = {}
    for c in all_cards:
        bucket.setdefault(c["column"], []).append(str(c.get("title", "")).strip())
    dtitle = str(detail.get("card_title") or "").strip()
    if dtitle and not any(dtitle in v for v in bucket.values()):
        dcol = detail.get("list_name") if detail.get("list_name") in cols else cols[0]
        bucket.setdefault(dcol, []).insert(0, dtitle)
    lists = list(cols)
    for name in cols:
        titles = [t for t in bucket.get(name, []) if t]
        if dtitle in titles and len(titles) > 4:
            titles.remove(dtitle)
            titles = titles[:3] + [dtitle]
        bucket[name] = titles[:4]

    decorate = []
    for idx, name in enumerate(lists):
        for title in bucket[name][:1]:
            decorate.append({"title": title, "tag": dbs.guess_tag(title), "offset": min(idx + 1, 5)})
    tags = sorted({d["tag"] for d in decorate}) or ["工作"]

    board_name = vs.get("board_name") or copy.get("board_name") or "今日看板"
    DEMO.clear()
    DEMO.update({
        "project": "Heyban内容包",
        "board": f"{day} · {board_name}",
        "lists": lists,
        "cards": bucket,
        "decorate": decorate,
        "tags": tags,
        "detail_title": detail.get("card_title") or bucket[cols[0]][0],
        "detail": {
            "card_title": detail.get("card_title", ""),
            "description": detail.get("description", ""),
            "priority": detail.get("priority", "中"),
            "complexity": detail.get("complexity", "1（约 10 分钟）"),
            "checklist": detail.get("checklist", []),
            "comments": detail.get("comments", []),
            "follow": detail.get("follow", True),
        },
    })
    STATE = ROOT / "config" / f"heyban-daily-{day}.json"
    REAL = ROOT / "output" / day / "shots"
    log(f"当日内容看板：{DEMO['board']} · {len(lists)} 列 / "
        f"{sum(len(v) for v in bucket.values())} 张卡")
    log(f"  状态 {STATE.name}　截图目录 output/{day}/shots/")
    return pack


def log(msg: str) -> None:
    print(msg, flush=True)


def load_auth() -> tuple[str, str]:
    if not AUTH.exists():
        raise SystemExit(f"缺少凭据文件：{AUTH}")
    d = json.loads(AUTH.read_text(encoding="utf-8"))
    email, password = d.get("email", "").strip(), d.get("password", "")
    if not email or not password:
        raise SystemExit("请先在 config/heyban.auth.json 里填入 email 与 password")
    return email, password


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(s: dict) -> None:
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def probe(page, tag: str, outdir: Path) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(outdir / f"{tag}.png"))
    info = page.evaluate("""() => {
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      return {
        url: location.href, title: document.title,
        buttons: [...document.querySelectorAll('button,[role="button"]')]
          .filter(vis).map(e => e.innerText.trim()).filter(Boolean).slice(0, 80),
        inputs: [...document.querySelectorAll('input,textarea')]
          .filter(vis).map(e => ({name: e.name, placeholder: e.placeholder, type: e.type})).slice(0, 40),
        links: [...document.querySelectorAll('a')]
          .filter(vis).map(e => ({t: e.innerText.trim(), h: e.getAttribute('href')}))
          .filter(x => x.t).slice(0, 50),
        text: document.body.innerText.slice(0, 2000)
      };
    }""")
    (outdir / f"{tag}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return info


# ---------------------------------------------------------------- 登录
def login(page, email: str, password: str) -> None:
    page.goto(BASE, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(1600)
    if page.locator('input[name="emailOrUsername"]').count() == 0:
        log("已是登录态，跳过登录")
        return
    page.fill('input[name="emailOrUsername"]', email)
    page.fill('input[name="password"]', password)
    page.locator("button").first.click()
    page.wait_for_timeout(3200)
    if "/login" in page.url:
        body = page.locator("body").inner_text()[:400]
        raise RuntimeError(f"登录未成功，仍在登录页。页面提示：{body}")
    log("登录成功")


# ---------------------------------------------------------------- 项目 / 看板
def ensure_project_and_board(page, state: dict) -> str:
    """返回看板 URL；已存在则复用，否则创建项目与看板。"""
    if state.get("board_url"):
        log(f"复用已有看板 {state['board_url']}")
        return state["board_url"]

    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    existing = page.locator("a").filter(has_text=DEMO["project"])
    if existing.count() and not state.get("project_url"):
        state["project_url"] = "https://heyban.cn" + (existing.first.get_attribute("href") or "")
        log(f"发现同名项目，复用 {state['project_url']}")

    if not state.get("project_url"):
        page.get_by_text("创建项目", exact=True).first.click()
        page.wait_for_timeout(800)
        page.fill('input[name="name"]', DEMO["project"])
        page.locator("button").filter(has_text="创建项目").last.click()
        page.wait_for_timeout(2800)
        state["project_url"] = page.url
        log(f"创建项目：{DEMO['project']} → {page.url}")

    page.goto(state["project_url"], wait_until="domcontentloaded")
    page.wait_for_timeout(2200)
    # 项目页已存在看板时，顶部会有看板标签
    board_tab = page.locator("a").filter(has_text=DEMO["board"])
    if board_tab.count() and board_tab.first.get_attribute("href"):
        state["board_url"] = "https://heyban.cn" + board_tab.first.get_attribute("href")
    else:
        add_board = page.locator('button[class*="_addButton_"]')
        if add_board.count():
            add_board.last.click()
        else:
            page.mouse.click(142, 79)  # 旧版布局兜底
        page.wait_for_timeout(800)
        page.fill('input[name="name"]', DEMO["board"])
        page.locator("button").filter(has_text="创建看板").first.click()
        page.wait_for_timeout(3000)
        state["board_url"] = page.url
        log(f"创建看板：{DEMO['board']} → {page.url}")

    save_state(state)
    return state["board_url"]


# ---------------------------------------------------------------- 列表
def list_heads(page) -> list[str]:
    return page.locator('[class*="headerNameText"]').all_inner_texts()


def ensure_lists(page, board_url: str, state: dict) -> None:
    page.goto(board_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2400)
    heads = list_heads(page)
    log(f"当前列：{heads}")

    # 已有列按当天 columns 顺序改名（默认 Todo / Doing / Done 会全部改掉）
    for idx, target in enumerate(DEMO["lists"]):
        if idx >= len(heads):
            break
        if target in heads[idx]:
            continue
        page.locator('[class*="headerNameText"]').nth(idx).click()
        page.wait_for_timeout(500)
        ta = page.locator("textarea:visible").last
        ta.fill(target)
        ta.press("Enter")
        page.wait_for_timeout(900)
        log(f"  列 {idx+1} 改名为「{target}」")

    # 列数不足时补齐（原来是固定只补第 4 列；当日看板可能 3-5 列）
    page.goto(board_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    heads = list_heads(page)
    for idx in range(len(heads), len(DEMO["lists"])):
        target = DEMO["lists"][idx]
        add = page.locator('button[class*="addListButton"]')
        if add.count():
            add.last.click()
        else:
            page.get_by_role("button", name=re.compile(r"添加.*列表")).last.click()
        page.wait_for_timeout(700)
        inp = page.locator('input[name="name"]:visible')
        if inp.count():
            inp.last.fill(target)
        else:
            page.locator("input:visible").last.fill(target)
        confirm = page.locator("button").filter(has_text=re.compile(r"^添加列表$"))
        if confirm.count():
            confirm.last.click()
        else:
            inp.last.press("Enter") if inp.count() else page.locator("input:visible").last.press("Enter")
        page.wait_for_timeout(1800)
        log(f"  新增列「{target}」")
    log(f"最终列：{list_heads(page)}")


# ---------------------------------------------------------------- 卡片
def ensure_cards(page, board_url: str, state: dict) -> None:
    page.goto(board_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2400)
    done = set(state.get("cards_created", []))
    # 每张卡都在当前 DOM 里按列名重新找按钮，避免 DOM 重排导致落到相邻列。
    for list_name in DEMO["lists"]:
        titles = DEMO["cards"].get(list_name, [])
        if not titles:
            continue
        for title in titles:
            if title in done:
                continue
            if not page.evaluate(CLICK_ADD_CARD, list_name):
                page.goto(board_url, wait_until="domcontentloaded")
                page.wait_for_timeout(1800)
                if not page.evaluate(CLICK_ADD_CARD, list_name):
                    log(f"  ! 找不到列「{list_name}」的加卡按钮，跳过 {title}")
                    continue
            page.wait_for_timeout(500)
            ta = page.locator('textarea[name="name"]:visible').first
            ta.fill(title)
            submit = page.locator('button[class*="submitButton"]:visible')
            if submit.count():
                submit.first.click()
            else:
                add = page.locator("button").filter(has_text=re.compile(r"^添加卡片$"))
                if add.count():
                    add.last.click()
                else:
                    ta.press("Enter")
            page.wait_for_timeout(1100)
            done.add(title)
            state["cards_created"] = sorted(done)
            save_state(state)
            log(f"  + [{list_name}] {title}")
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)


def open_card(page, board_url: str, title: str, state: dict) -> str | None:
    """点击卡片进入详情页，返回并缓存 URL。"""
    cache = state.setdefault("card_urls", {})
    if cache.get(title):
        url = cache[title]
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(1800)
        return url
    page.goto(board_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2200)
    loc = page.get_by_text(title, exact=False).first
    if loc.count() == 0:
        log(f"  ! 找不到卡片「{title}」")
        return None
    loc.click()
    page.wait_for_timeout(1800)
    if "/cards/" not in page.url:
        log(f"  ! 打开卡片失败：{title} → {page.url}")
        return None
    cache[title] = page.url
    save_state(state)
    return page.url


def ensure_tags(page, state: dict) -> None:
    """在详情卡片上创建示例标签（创建后全看板可用）。

    只用 state 记录判断是否已创建，不再用全页文本匹配「标签已存在」——
    列名可能与标签同名（例如列名「等回复」与标签「等回复」），会误判成已存在。
    """
    known = set(state.get("tags_created", []))
    missing = [t for t in DEMO["tags"] if t not in known]
    if not missing:
        log("标签已齐备")
        return
    for tag in missing:
        try:
            page.get_by_text("标签", exact=True).last.click()
            page.wait_for_timeout(600)
            create = page.get_by_text("创建新标签", exact=True)
            if create.count():
                create.click()
                page.wait_for_timeout(600)
                page.locator('input[name="name"]:visible').last.fill(tag)
                page.get_by_text("创建标签", exact=True).last.click()
                page.wait_for_timeout(1000)
                log(f"  创建标签「{tag}」")
        except Exception as e:
            log(f"  ! 标签「{tag}」跳过：{str(e)[:80]}")
        known.add(tag)
        state["tags_created"] = sorted(known)
        save_state(state)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)


def decorate_cards(page, board_url: str, state: dict) -> None:
    """给指定卡片设置标签与截止日期。"""
    today = date.today()
    done = set(state.get("decorated", []))
    for spec in DEMO["decorate"]:
        title, tag, offset = spec["title"], spec["tag"], spec["offset"]
        if title in done:
            continue
        url = open_card(page, board_url, title, state)
        if not url:
            continue
        # 标签
        try:
            page.get_by_text("标签", exact=True).last.click()
            page.wait_for_timeout(600)
            item = page.get_by_text(tag, exact=True).last
            if item.count():
                item.click()
                page.wait_for_timeout(800)
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
        except Exception as e:
            log(f"  ! 标签设置失败 {title}: {str(e)[:90]}")
        # 截止日期
        try:
            page.locator("button").filter(has_text="日期").last.click()
            page.wait_for_timeout(700)
            d = page.locator('input[name="date"]:visible')
            if d.count():
                d.last.fill((today + timedelta(days=offset)).isoformat())
                page.wait_for_timeout(250)
                page.locator("button").filter(has_text="保存").last.click()
                page.wait_for_timeout(1000)
        except Exception as e:
            log(f"  ! 日期设置失败 {title}: {str(e)[:90]}")
        done.add(title)
        state["decorated"] = sorted(done)
        save_state(state)
        log(f"  ✎ 装饰卡片「{title}」→ 标签 {tag} / 截止 {(today + timedelta(days=offset)).isoformat()}")


# ---------------------------------------------------------------- 卡片封面
# 封面是 heyban 真实存在的卡片字段（收件箱截图右侧「添加 → 封面」入口已核实），
# 只给卡片上色，不新增任何功能。目的是让看板截图更饱满、不像纯文字待办。
# 颜色按 class 子串匹配（如 _backgroundSky_），比按索引稳定；每列首卡轮换一组柔和色。
COVER_COLORS = ["_backgroundSky_", "_backgroundOrange_", "_backgroundLime_",
                "_backgroundPink_", "_backgroundAntiqueBlue_", "_backgroundApricotRed_"]


def decorate_covers(page, board_url: str, state: dict) -> None:
    """截图前给每列首卡设置封面（真实功能），state 幂等；失败逐张跳过、不中断。"""
    done = set(state.get("covers_done", []))
    # 每列取首卡，最多 4 张；避免整板全上色反而花哨。
    targets: list[tuple[str, int]] = []
    color_i = 0
    for name in DEMO["lists"]:
        titles = DEMO["cards"].get(name, [])
        if not titles:
            continue
        title = titles[0]
        if title in done:
            color_i += 1
            continue
        targets.append((title, color_i % len(COVER_COLORS)))
        color_i += 1
    if not targets:
        return
    log(f"设置卡片封面：{len(targets)} 张…")
    for title, ci in targets:
        url = open_card(page, board_url, title, state)
        if not url:
            continue
        try:
            page.locator('button[class*="actionButton"]').filter(has_text="封面").last.click()
            page.wait_for_timeout(650)
            styles = page.locator('button[class*="_b_u1grt_"]')
            if styles.count():
                styles.first.click()  # 第 1 种样式（色带预览）
                page.wait_for_timeout(500)
            colors = page.locator(f'button[class*="{COVER_COLORS[ci]}"]')
            if colors.count() == 0:  # 该色不存在则回退首个渐变色
                colors = page.locator('button[class*="_gradientButton_"]')
            if colors.count() == 0:
                page.keyboard.press("Escape")
                continue
            colors.first.click()
            page.wait_for_timeout(800)
            page.keyboard.press("Escape")
            page.wait_for_timeout(350)
            done.add(title)
            state["covers_done"] = sorted(done)
            save_state(state)
            log(f"  ✎ 封面「{title}」→ {COVER_COLORS[ci]}")
        except Exception as e:
            log(f"  ! 封面设置失败 {title}：{str(e)[:80]}")
            page.keyboard.press("Escape")


# ---------------------------------------------------------------- 详情字段
def enrich_detail(page, board_url: str, state: dict) -> None:
    """把行业配置里的详情字段写到线上主卡，让真实详情截图也有内容。

    仅在 --industry 且非 --refresh 时执行。每一步都重新打开卡片，
    避免某个字段的弹层残留影响下一步；state 记录已补齐，重复运行不会叠加清单/评论。
    """
    cfg = DEMO.get("detail")
    if not cfg:
        return
    if state.get("detail_enriched") == cfg.get("card_title"):
        log("主卡详情字段已补齐")
        return
    card_url = open_card(page, board_url, DEMO["detail_title"], state)
    if not card_url:
        return
    log("补齐主卡详情字段…")

    def fresh():
        page.goto(card_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1900)

    def action(text):
        return page.locator('button[class*="actionButton"]').filter(has_text=text).last

    def attempt(name, fn):
        try:
            fn()
            log(f"  ✎ {name}")
        except Exception as e:
            log(f"  ! {name} 跳过：{str(e)[:90]}")

    def do_description():
        fresh()
        page.get_by_text("添加更多详细描述", exact=True).last.click()
        page.wait_for_timeout(650)
        page.locator(".CodeMirror").first.click()
        page.keyboard.insert_text(cfg["description"])
        page.wait_for_timeout(500)
        page.keyboard.press("Control+Enter")  # EasyMDE 的保存快捷键
        page.wait_for_timeout(900)
    attempt("描述", do_description)

    def do_complexity():
        fresh()
        action("复杂度").click()
        page.wait_for_timeout(600)
        m = re.match(r"\d+", str(cfg.get("complexity", "1")))
        page.locator('input[placeholder*="复杂度"]:visible').last.fill(m.group(0) if m else "1")
        page.get_by_text("保存", exact=True).last.click()
        page.wait_for_timeout(700)
    attempt("复杂度", do_complexity)

    def do_checklist():
        fresh()
        action("清单").click()
        page.wait_for_timeout(600)
        page.locator('input[name="name"]:visible').last.fill("本卡步骤")
        page.get_by_text("添加清单", exact=True).last.click()
        page.wait_for_timeout(1100)
        for item in cfg.get("checklist", []):
            cand = page.locator('input[placeholder*="检查项"]:visible')
            if cand.count() == 0:
                cand = page.locator('input[name="name"]:visible')
            if cand.count() == 0:
                break
            cand.last.fill(item["text"])
            cand.last.press("Enter")
            page.wait_for_timeout(550)
        boxes = page.locator('input[type="checkbox"]:visible')
        for i, item in enumerate(cfg.get("checklist", [])):
            if item.get("done") and i < boxes.count():
                try:
                    boxes.nth(i).check(force=True)
                    page.wait_for_timeout(350)
                except Exception:
                    pass
    attempt("清单与勾选", do_checklist)

    def do_member():
        fresh()
        action("成员").click()
        page.wait_for_timeout(650)
        item = page.locator('[class*="menuItem"]').filter(has_text="演示账号").last
        if item.count():
            item.click()
            page.wait_for_timeout(600)
    attempt("成员", do_member)

    if cfg.get("follow"):
        def do_follow():
            fresh()
            action("关注").click()
            page.wait_for_timeout(600)
        attempt("关注", do_follow)

    for c in cfg.get("comments", []):
        def do_comment(text=c["text"]):
            fresh()
            if text in page.locator("body").inner_text():
                return
            ta = page.locator('textarea[placeholder*="ctrl+enter"]:visible').last
            ta.fill(text)
            ta.press("Control+Enter")
            page.wait_for_timeout(800)
        attempt(f"评论「{c['text'][:10]}」", do_comment)

    state["detail_enriched"] = cfg.get("card_title", "")
    save_state(state)


# ---------------------------------------------------------------- 截图
def capture(page, board_url: str, state: dict) -> None:
    REAL.mkdir(parents=True, exist_ok=True)
    # 看板总览：先把页面切回干净状态
    page.goto(board_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2600)
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)
    page.screenshot(path=str(REAL / "board.png"))
    log(f"  ✓ {REAL.relative_to(ROOT)}/board.png  {(REAL / 'board.png').stat().st_size // 1024} KB")

    # 卡片详情：打开配置里的主卡片，显示标签与截止日期
    url = open_card(page, board_url, DEMO["detail_title"], state)
    if url:
        page.wait_for_timeout(900)
        page.screenshot(path=str(REAL / "detail.png"))
        log(f"  ✓ {REAL.relative_to(ROOT)}/detail.png  {(REAL / 'detail.png').stat().st_size // 1024} KB")
    state["captured_at"] = date.today().isoformat()
    save_state(state)


# ---------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="只登录并探测 UI 结构")
    ap.add_argument("--refresh", action="store_true", help="只重新截图，不改动线上数据")
    ap.add_argument("--headful", action="store_true", help="用有界面窗口运行")
    ap.add_argument("--industry", help="用指定行业的示例看板建数据并截图（会创建线上项目/卡片）")
    ap.add_argument("--date", help="按当天 pack.json 的 video_story 建看板/卡片并截图到 output/<date>/shots/")
    ap.add_argument("--list-industries", action="store_true", help="列出全部行业示例看板，不登录")
    args = ap.parse_args()

    if args.list_industries:
        doc = boards.load()
        for iid, ind in doc["industries"].items():
            n = sum(len(c["cards"]) for c in ind["lists"])
            print(f"  {iid:12s} {ind['name']:<18s} 模板={ind['template_category']:<6s} "
                  f"视图={'/'.join(ind['views']):<18s} {len(ind['lists'])} 列 / {n} 张卡")
        print("\n配置源：config/industry-boards.json　｜　"
              "本机预览（无需登录）：python3 heyban/scripts/industry_boards.py --render")
        return 0

    if args.date and args.industry:
        raise SystemExit("--date 与 --industry 不能同时使用")
    if args.date:
        apply_daily(args.date)
    if args.industry:
        apply_industry(args.industry)

    email, password = load_auth()
    state = load_state()
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=CHROME, headless=not args.headful, args=["--no-sandbox"]
        )
        ctx = browser.new_context(
            viewport=VIEWPORT, device_scale_factor=SCALE, locale="zh-CN"
        )
        page = ctx.new_page()
        try:
            login(page, email, password)
            if args.probe:
                info = probe(page, "after_login", PROBE_DIR)
                log(f"URL: {info['url']}")
                log(f"按钮: {info['buttons'][:20]}")
                log(f"探测结果：{PROBE_DIR}/after_login.json")
                return 0

            board_url = ensure_project_and_board(page, state)
            if not args.refresh:
                ensure_lists(page, board_url, state)
                ensure_cards(page, board_url, state)
                url = open_card(page, board_url, DEMO["detail_title"], state)
                if url:
                    ensure_tags(page, state)
                decorate_cards(page, board_url, state)
                if args.industry or args.date:
                    enrich_detail(page, board_url, state)
                    decorate_covers(page, board_url, state)  # 截图前给部分卡上封面，页面更饱满
            capture(page, board_url, state)
            log(f"\n完成：{REAL}/board.png 与 {REAL}/detail.png")
            log(f"看板地址：{board_url}")
        finally:
            ctx.close()
            browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
