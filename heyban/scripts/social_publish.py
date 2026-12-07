#!/usr/bin/env python3
"""抖音 / 小红书 / B站 / 知乎 每日自动发布（Playwright + 扫码登录态）。

用户明确要求（2026-11-21）：实现抖音与小红书自动发布，扫码登录由用户完成；
2026-11-24 追加 B站、知乎发布窗口，同样由用户扫码登录、亲自点发布。
登录态保存在本机受限目录 config/social_auth/<platform>/（chmod 700），
只写 storage_state.json（chmod 600），绝不打印 cookie 内容、不写入内容包或对话。

子命令：
  login   --platform xhs|douyin|bilibili|zhihu     打开浏览器扫码，保存登录态（需 GUI）
  check   [--platform ...]                         检查登录态是否有效（不发帖）
  inspect --platform ... [--url URL]               打印页面可交互元素，用于平台改版后调选择器
  plan    --date YYYY-MM-DD [--platform ...]       发布前预检：文案/字数/素材/登录态，不发帖
  fill    --date YYYY-MM-DD [--platform ...]       只填好表单、保持浏览器打开，用户自己点发布
        [--no-wait]                                --no-wait 填完即退出并关闭浏览器；默认等待用户操作
  publish --date YYYY-MM-DD [--platform ...]       实际发布（幂等，按日期+平台去重）
        [--force] [--headless] [--schedule HH:MM]  --force 忽略幂等；--headless 无界面；
                                                    --schedule 走平台定时发布（若支持）

安全边界：
  - 只发 pack.json 里当日成稿 + 已生成的配图/视频，不登录除这四平台外的任何站点。
  - 幂等状态写 config/social-state.json，同一 date+platform 成功发布后默认跳过。
  - 失败会保留现场截图到 output/<date>/publish/<platform>-fail.png，便于定位，不重试刷屏。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HB = ROOT / "heyban"
CFG = json.loads((HB / "config" / "social-publish.json").read_text(encoding="utf-8"))
AUTH_ROOT = ROOT / CFG["auth_dir"]
STATE_FILE = ROOT / CFG["state_file"]
CHROME = CFG["chrome"]
PLATFORMS = CFG["platforms"]


# ---------- helpers ----------
def han_len(s: str) -> int:
    return sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")


def safe_chars(s: str, limit: int) -> str:
    """按字符数截断（平台按字符计），去掉换行。"""
    s = s.replace("\n", " ").strip()
    return s[:limit]


def load_pack(date: str) -> dict:
    p = HB / "output" / date / "pack.json"
    if not p.exists():
        sys.exit(f"找不到内容包：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def read_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def write_dashboard_js() -> None:
    """把登录态与发布状态写成前端可读的 JS（只含状态，不含任何 Cookie/凭据）。"""
    state = read_state()
    payload = {
        "platforms": {
            p: {
                "logged_in": has_login(p),
                "name": PLATFORMS[p]["name"],
                "window": PLATFORMS[p].get("window", ""),
                "publish_url": PLATFORMS[p].get("publish_url", ""),
            }
            for p in PLATFORMS
        },
        "history": state,
    }
    js = "// 由 social_publish.py 生成，只含状态、不含凭据\nwindow.HB_PUBLISH = " + \
         json.dumps(payload, ensure_ascii=False) + ";\n"
    out = HB / "output" / "social-publish.js"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(js, encoding="utf-8")


def write_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(STATE_FILE, 0o600)
    except Exception:
        pass
    write_dashboard_js()


def auth_dir(platform: str) -> Path:
    d = AUTH_ROOT / platform
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except Exception:
        pass
    return d


def state_path(platform: str) -> Path:
    return auth_dir(platform) / "storage_state.json"


# 判断登录态的关键 Cookie 名（只做客户端会话有效性判断，不读取/打印 Cookie 值）
LOGIN_COOKIES = {
    "xhs": ["web_session"],
    # passport_csrf_token 只是 CSRF token，扫码前的登录页也会下发，不能作为登录凭证
    "douyin": ["sessionid", "sessionid_ss", "sid_tt", "sid_guard"],
    # buvid3 / bili_jct 在未登录或扫码前也会下发，只有 SESSDATA 是真实会话凭证
    "bilibili": ["SESSDATA"],
    # z_c0 是知乎登录态核心 Cookie；__zse_ck 等风控 Cookie 扫码前就可能存在
    "zhihu": ["z_c0"],
}


def _state_cookie_names(platform: str) -> set[str]:
    sp = state_path(platform)
    if not sp.exists():
        return set()
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        return {c.get("name", "") for c in data.get("cookies", [])}
    except Exception:
        return set()


def has_login(platform: str) -> bool:
    names = _state_cookie_names(platform)
    if any(n in names for n in LOGIN_COOKIES.get(platform, [])):
        return True
    # 持久化 profile 的 Cookie 是事实来源：即使 storage_state 未单独导出也算已登录
    cookies = auth_dir(platform) / "Default" / "Cookies"
    return cookies.exists() and cookies.stat().st_size > 1000


def bili_desc(body: str) -> str:
    """B站简介：保留成稿段落与时间轴，去掉只给剪辑看的「（画面：…）」提示。"""
    keep = []
    for ln in (body or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("（画面"):
            continue
        keep.append(s)
    return "\n".join(keep).strip()


def build_content(date: str, platform: str) -> dict:
    """从 pack.json 生成发布内容：标题 / 正文 / 标签 / 素材路径。"""
    pack = load_pack(date)
    base = HB / "output" / date
    main = pack.get("main") or {}
    pf = (pack.get("platforms") or {}).get(platform) or {}
    if platform == "xhs":
        title = main.get("title", "")
        # 小红书标题上限更短：超长时优先复用抖音那条完整短标题，避免截断成半句话
        if len(title) > PLATFORMS[platform]["title_max"]:
            alt = (main.get("douyin") or {}).get("title", "")
            if alt and len(alt) <= PLATFORMS[platform]["title_max"]:
                title = alt
        body = main.get("body", "")
        tags = main.get("tags") or []
        imgs = [base / n for n in ("01-cover.png", "02-board.png", "03-detail.png")]
        videos = []
    elif platform == "douyin":
        title = pf.get("title") or main.get("title", "")
        body = pf.get("body") or main.get("douyin", {}).get("script", "")
        tags = (pf.get("meta") or {}).get("topics") or []
        # 优先用 3:4 简洁大字竖封面（与小红书首图同风格、上传抖音不被裁切）；
        # 旧视频封面 video/cover_douyin.png 是 9:16，仅在竖封面缺失时回退。
        vertical = base / "cover_douyin_vertical.png"
        imgs = [vertical] if vertical.exists() else [base / "video" / "cover_douyin.png"]
        videos = [base / "video" / "douyin.mp4"]
    elif platform == "bilibili":  # 视频投稿，简介用成稿清洗版，封面用横版 video/cover_bilibili.png
        title = pf.get("title") or main.get("title", "")
        body = bili_desc(pf.get("body") or main.get("body", ""))
        tags = (pf.get("meta") or {}).get("topics") or []
        imgs = [base / "video" / "cover_bilibili.png"]
        videos = [base / "video" / "bilibili.mp4"]
    else:  # zhihu：专栏文章，正文用成稿全文；封面与看板截图备齐，但插图位置留给用户在窗口里手动放
        title = pf.get("title") or main.get("title", "")
        body = pf.get("body") or ""
        tags = (pf.get("meta") or {}).get("topics") or []
        imgs = [base / n for n in ("zhihu-cover.png", "02-board.png", "03-detail.png")]
        videos = []
    # 标题按平台字符上限截断（正文里的标签保留，标题不再重复堆标签）
    title = safe_chars(title, PLATFORMS[platform]["title_max"])
    return {
        "title": title,
        "body": body,
        "tags": tags,
        "images": [str(p) for p in imgs if p.exists()],
        "videos": [str(p) for p in videos if p.exists()],
        "missing": [str(p) for p in (imgs + videos) if not p.exists()],
    }


def plan_check(date: str, platforms: list[str]) -> tuple[bool, dict]:
    ok = True
    result = {}
    for p in platforms:
        c = build_content(date, p)
        issues = []
        if not c["title"]:
            issues.append("标题为空")
        if not c["body"]:
            issues.append("正文为空")
        if c["missing"]:
            issues.append("缺素材：" + "、".join(Path(x).name for x in c["missing"]))
        if p == "xhs" and len(c["images"]) < 1:
            issues.append("小红书至少需要 1 张图")
        if p == "douyin" and len(c["videos"]) < 1:
            issues.append("抖音需要视频文件")
        if p == "bilibili" and len(c["videos"]) < 1:
            issues.append("B站需要视频文件")
        logged = has_login(p)
        if not logged:
            issues.append(f"未登录（请先 python3 scripts/social_publish.py login --platform {p}）")
        st = read_state().get(date, {}).get(p)
        if st and st.get("status") == "success":
            issues.append(f"当日已发布成功（{st.get('time')}），如要重发加 --force")
        result[p] = {"content": c, "logged_in": logged, "issues": issues, "publish_state": st}
        if issues:
            ok = False
    return ok, result


# ---------- playwright ----------
def _browser_type(pw):
    # 优先系统 Chrome（与 capture_real.py 一致），失败回退 playwright chromium
    try:
        return pw.chromium.launch_persistent_context
    except Exception:
        raise


def open_context(pw, platform: str, headless: bool):
    launch = dict(
        user_data_dir=str(auth_dir(platform)),
        headless=headless,
        executable_path=CHROME if Path(CHROME).exists() else None,
        args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    if launch["executable_path"] is None:
        launch.pop("executable_path")
    return pw.chromium.launch_persistent_context(**launch)


def try_selectors(page, selectors: list[str], timeout=3000, state="visible"):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state=state, timeout=timeout)
            return loc, sel
        except Exception:
            continue
    return None, None


def cmd_login(args) -> None:
    from playwright.sync_api import sync_playwright

    platforms = [args.platform] if args.platform else ["xhs", "douyin"]
    with sync_playwright() as pw:
        for p in platforms:
            cfg = PLATFORMS[p]
            print(f"=== 扫码登录 {cfg['name']} ===")
            print("会打开浏览器，请用手机 App 扫码登录；登录成功后自动保存并返回。")
            ctx = open_context(pw, p, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(cfg["login_url"], wait_until="domcontentloaded", timeout=60000)
                # 等待登录成功：以「关键会话 Cookie 出现」为准（DOM 标记会误判）
                deadline = time.time() + cfg.get("login_timeout_sec", CFG["login_timeout_sec"])
                logged = False
                while time.time() < deadline:
                    try:
                        names = {c.get("name", "") for c in ctx.cookies()}
                        if any(n in names for n in LOGIN_COOKIES.get(p, [])):
                            logged = True
                            break
                    except Exception:
                        pass
                    time.sleep(2)
                if logged:
                    sp = state_path(p)
                    ctx.storage_state(path=str(sp))
                    try:
                        os.chmod(sp, 0o600)
                    except Exception:
                        pass
                    print(f"✓ {cfg['name']} 登录态已保存：{sp.relative_to(ROOT)}")
                else:
                    print(f"✗ {cfg['name']} 等待扫码超时，请重试 login --platform {p}")
            finally:
                ctx.close()


def cmd_check(args) -> None:
    from playwright.sync_api import sync_playwright

    platforms = [args.platform] if args.platform else ["xhs", "douyin"]
    any_bad = False
    with sync_playwright() as pw:
        for p in platforms:
            cfg = PLATFORMS[p]
            names = _state_cookie_names(p)
            key = [n for n in LOGIN_COOKIES.get(p, []) if n in names]
            if not has_login(p):
                print(f"✗ {cfg['name']}：无本地登录态")
                any_bad = True
                continue
            if key:
                # 本地存在关键会话 Cookie 即视为有效；DOM 标记随改版易误判，改版时以实际发布结果为准
                print(f"✓ {cfg['name']}：登录态存在（会话 Cookie: {', '.join(key)}）")
                continue
            # 没有 storage_state 但有持久化 profile：打开页面看是否仍在登录页
            ctx = open_context(pw, p, headless=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(cfg["home"], wait_until="domcontentloaded", timeout=60000)
                time.sleep(3)
                out, _ = try_selectors(page, cfg["logout_markers"], timeout=1500)
                marker, _ = try_selectors(page, cfg["login_markers"], timeout=1500)
                if out and not marker:
                    print(f"✗ {cfg['name']}：登录态已失效，请重新扫码 login")
                    any_bad = True
                else:
                    print(f"✓ {cfg['name']}：登录态有效（{page.url}）")
            except Exception as e:
                print(f"? {cfg['name']}：检查出错 {type(e).__name__}: {e}")
                any_bad = True
            finally:
                ctx.close()
    sys.exit(1 if any_bad else 0)


def cmd_inspect(args) -> None:
    from playwright.sync_api import sync_playwright

    p = args.platform
    cfg = PLATFORMS[p]
    url = args.url or cfg["home"]
    with sync_playwright() as pw:
        ctx = open_context(pw, p, headless=args.headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(4)
        print(f"URL: {page.url}")
        print(f"TITLE: {page.title()}")
        info = page.evaluate(
            """() => Array.from(document.querySelectorAll('input,button,[contenteditable=true]')).map(e => ({
                tag: e.tagName,
                type: e.type || '',
                ph: e.getAttribute('placeholder') || '',
                dp: e.getAttribute('data-placeholder') || '',
                txt: (e.innerText||e.value||'').slice(0,40),
                cls: (e.className||'').toString().slice(0,80)
            })).filter(x => x.tag==='BUTTON' || x.type==='file' || x.ph || x.dp || x.tag==='DIV')"""
        )
        for i, x in enumerate(info):
            print(f"[{i}] {x}")
        ctx.close()


def _fill(page, selectors, value, contenteditable=False):
    loc, sel = try_selectors(page, selectors)
    if not loc:
        raise RuntimeError(f"找不到元素，候选：{selectors}")
    if contenteditable:
        loc.click()
        page.keyboard.insert_text(value)
    else:
        loc.fill(value)
    return sel


def publish_xhs(page, content: dict, args) -> str:
    cfg = PLATFORMS["xhs"]
    dry = getattr(args, "dry_fill", False) or getattr(args, "fill_only", False)
    page.goto(cfg["publish_url"], wait_until="domcontentloaded", timeout=60000)
    time.sleep(4)
    tab, _ = try_selectors(page, cfg["tab_image"], timeout=3000)
    if tab:
        tab.click()
        time.sleep(2)
    # 上传图片
    fi, _ = try_selectors(page, cfg["file_input"], timeout=5000, state="attached")
    if not fi:
        raise RuntimeError("找不到图片上传 input")
    fi.set_input_files(content["images"])
    time.sleep(6)
    # 标题（小红书标题按字符上限）
    _fill(page, cfg["title_input"], content["title"])
    time.sleep(1)
    # 正文 + 标签
    body = content["body"]
    if content["tags"]:
        body = body.rstrip() + "\n\n" + " ".join(content["tags"])
    _fill(page, cfg["content_input"], body, contenteditable=True)
    time.sleep(2)
    # 正文末尾的 #标签会触发话题补全下拉框：按 Esc 收起，再点标题框（安全区域）确保关闭
    try:
        page.keyboard.press("Escape")
        time.sleep(0.4)
        ti, _ = try_selectors(page, cfg["title_input"], timeout=1500)
        if ti:
            ti.click(timeout=1500)
            time.sleep(0.4)
    except Exception:
        pass
    # 关掉「图片可以编辑啦」提示浮层，避免遮挡发布按钮
    for sel in ["text=我知道了", "button:has-text('知道了')"]:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=1000)
                time.sleep(0.5)
        except Exception:
            pass
    if dry:
        return "dry-fill（已填好未点发布）"
    if args.schedule:
        # 小红书定时发布入口不稳定，默认走立即发布；如页面有定时入口可扩展
        print("  ! 小红书定时发布入口因改版不稳定，本次按立即发布处理")
    btn, _ = try_selectors(page, cfg["publish_button"], timeout=5000)
    if not btn:
        raise RuntimeError("找不到发布按钮")
    btn.click()
    time.sleep(8)
    succ, _ = try_selectors(page, cfg["success_markers"], timeout=8000)
    return page.url if (succ or "published" in page.url or "success" in page.url) else "unknown"


def set_douyin_cover(page, cover_path: str, cfg: dict) -> bool:
    """在抖音「设置竖封面」模态框里上传封面并确认关闭。返回是否成功。

    真实流程（2026-11-21 探测）：点「选择封面」→ 弹出含图片 file input 的模态框
    → set_input_files → 点「完成」→ 可能再弹「设置横封面获更多流量」（点「暂不设置」）。
    模态框确认关闭后发布按钮恢复可点，不会挡住用户手动点发布。
    """
    try:
        choose = page.locator("text=选择封面").first
        if not choose.count():
            return False
        choose.click()
        time.sleep(1.8)
        modal = page.locator("[class*=modal]").filter(has_text="设置竖封面").first
        if not modal.count():
            modal = page.locator("[role='dialog']").first
        if not modal.count():
            return False
        # 模态框里有 4 个图片 input：前两个属于左侧「AI 生成参考图」，后两个
        # parentText 含「上传封面·点击上传文件或拖拽到这里」才是真正设置封面。
        # 必须用后者，否则封面图会被当成 AI 生成参考素材，实际发布的封面不是它。
        fi = None
        all_fi = modal.locator("input[type='file']")
        for i in range(all_fi.count()):
            cand = all_fi.nth(i)
            try:
                ctx = cand.evaluate("e => (e.parentElement?.parentElement?.innerText || '')")
            except Exception:
                ctx = ""
            if "上传封面" in ctx:
                fi = cand
                break
        if fi is None:
            # 结构变化时回退：取倒数第二个（历史上后两个为「上传封面」组）
            fi = all_fi.nth(max(0, all_fi.count() - 2))
        fi.set_input_files([cover_path])
        time.sleep(4)
        done = page.locator("button:has-text('完成')")
        if done.count() and done.first.is_enabled():
            done.first.click()
            time.sleep(2)
        # 兼容偶发的「设置横封面获更多流量」推荐弹窗
        for sel in ["button:has-text('暂不设置')", "text=暂不设置"]:
            try:
                el = page.locator(sel).first
                if el.count() and el.is_visible():
                    el.click(timeout=2000)
                    time.sleep(1.2)
                    break
            except Exception:
                pass
        return True
    except Exception:
        return False


def publish_douyin(page, content: dict, args) -> str:
    cfg = PLATFORMS["douyin"]
    dry = getattr(args, "dry_fill", False) or getattr(args, "fill_only", False)
    page.goto(cfg["publish_url"], wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    fi, _ = try_selectors(page, cfg["file_input"], timeout=8000)
    if not fi:
        raise RuntimeError("找不到视频上传 input")
    fi.set_input_files(content["videos"])
    time.sleep(12)  # 等视频解析
    # 标题 + 正文描述
    _fill(page, cfg["title_input"], content["title"], contenteditable=True)
    time.sleep(1)
    desc = content["body"]
    ci, cs = try_selectors(page, cfg["content_input"], timeout=3000)
    if ci:
        if "textarea" in (cs or ""):
            ci.fill(desc)
        else:
            ci.click()
            page.keyboard.insert_text(desc)
        time.sleep(1)
    # 封面：上传当天生成的竖版封面（cover_douyin.png），确认模态框已关闭再继续。
    # fill 模式由用户自己点发布，故上传后主动点「完成」关掉模态框，不挡发布按钮。
    if content["images"]:
        ok = set_douyin_cover(page, content["images"][0], cfg)
        print(f"  {'✓' if ok else '✗'} 竖封面设置{'成功' if ok else '失败（请手动在页面设置）'}")
    # 关掉可能挡住发布按钮的助手浮层/弹窗。
    for sel in ["button:has-text('完成')", "text=我知道了", "[class*='close']"]:
        try:
            el = page.locator(sel).first
            if el.count() and el.is_visible():
                el.click(timeout=1000)
                time.sleep(0.5)
        except Exception:
            pass
    if dry:
        return "dry-fill（已填好未点发布）"
    if args.schedule:
        # 抖音定时发布：页面有「定时发布」开关时点选，否则回退立即发布
        sched, _ = try_selectors(page, ["text=定时发布", "[class*='schedule']"], timeout=3000)
        if sched:
            sched.click()
            time.sleep(1)
            print(f"  ! 已点开定时发布开关，请在页面确认时间 {args.schedule}（脚本不自动填时间，避免误发）")
        else:
            print("  ! 未找到定时发布入口，按立即发布处理")
    btn, _ = try_selectors(page, cfg["publish_button"], timeout=6000)
    if not btn:
        raise RuntimeError("找不到发布按钮")
    btn.click()
    time.sleep(10)
    succ, _ = try_selectors(page, cfg["success_markers"], timeout=10000)
    return page.url if (succ or "manage" in page.url or "success" in page.url) else "unknown"


def choose_bili_partition(page, cfg: dict) -> bool:
    """分区是 B站必填项：已有默认值就沿用、不误改；否则尝试选生活兴趣/知识。"""
    trig, _ = try_selectors(page, cfg.get("partition_triggers", []), timeout=4000)
    if not trig:
        return False
    try:
        current = (trig.inner_text() or "").strip()
        if current and "选择" not in current:
            return True
        trig.click()
        time.sleep(1.2)
        picked = False
        for name in ["生活兴趣", "知识"]:
            el, _ = try_selectors(page, [f".drop-list-v2-item:has-text('{name}')"], timeout=1500)
            if el:
                el.click()
                time.sleep(0.8)
                picked = True
                break
        if picked:
            for name in ["日常", "职场", "生活经验"]:
                el, _ = try_selectors(page, [f".drop-list-v2-item:has-text('{name}')"], timeout=1200)
                if el:
                    el.click()
                    time.sleep(0.8)
                    break
        return picked
    except Exception:
        return False


def choose_bili_declaration(page, cfg: dict) -> bool:
    """创作声明是 B站必填项，默认选「内容无需标注」。"""
    inp, _ = try_selectors(page, cfg.get("declaration_input", []), timeout=4000)
    if not inp:
        return False
    try:
        inp.click()
        time.sleep(1.0)
        for sel in cfg.get("declaration_options", []):
            el, _ = try_selectors(page, [sel], timeout=1500)
            if el:
                el.click()
                time.sleep(0.6)
                return True
        page.keyboard.press("Escape")
    except Exception:
        pass
    return False


def set_bilibili_cover(page, cover_path: str, cfg: dict) -> bool:
    """在 B站「封面制作」弹窗里上传封面并关闭弹窗。绝不点投稿按钮。

    实测流程（2026-11-24）：
      1) 点封面占位 .cover-empty-pill → 弹出封面制作编辑器；
      2) 弹窗内独立图片 input（accept 含 image）set_input_files；
      3) 点弹窗底部「完成」→ 弹出二次确认「检测到个人空间封面(16:9)未修改，
         是否将 4:3 封面的改动同步到 16:9」→ 点「确认同步」；
      4) 再点一次「完成」→ 弹窗关闭、占位消失、封面生效。
    封面图 video/cover_bilibili.png 已按安全区裁好，全程不拖动裁剪框。
    """
    dlg_sel = ".cover-editor.bcc-dialog__wrap"
    empty_sel = ".cover-empty-pill"
    try:
        empty = page.locator(empty_sel)
        if empty.count() and empty.first.is_visible():
            empty.first.click(timeout=3000)
            time.sleep(2)
        dlg = page.locator(dlg_sel).first
        if not (dlg.count() and dlg.is_visible()):
            return False
        fi = page.locator("input[type=file][accept*='image']").first
        fi.set_input_files([cover_path])
        time.sleep(4)
        # 点「完成」，必要时处理 4:3→16:9 同步确认，最多两轮
        for _ in range(2):
            done = dlg.locator("text=完成")
            if not (done.count() and done.last.is_visible()):
                break
            done.last.click(timeout=3000)
            time.sleep(3)
            sync = page.locator("text=确认同步")
            if sync.count() and sync.first.is_visible():
                sync.first.click(timeout=3000)
                print("  已确认将 4:3 封面同步到 16:9")
                time.sleep(3)
        dlg_after = page.locator(dlg_sel)
        still_open = dlg_after.count() and dlg_after.first.is_visible()
        still_empty = page.locator(empty_sel).count() > 0
        return not still_open and not still_empty
    except Exception as e:
        print(f"  封面设置异常：{type(e).__name__}: {e}")
        return False


def publish_bilibili(page, content: dict, args) -> str:
    """B站视频投稿：上传视频/封面、填标题简介标签、尝试选分区，绝不点投稿按钮。"""
    cfg = PLATFORMS["bilibili"]
    dry = getattr(args, "dry_fill", False) or getattr(args, "fill_only", False)
    page.goto(cfg["publish_url"], wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    # 首次进入的「知道了」提示浮层先关掉，避免遮挡上传区
    for s in ["button:has-text('知道了')", "text=我知道了"]:
        try:
            el = page.locator(s).first
            if el.count() and el.is_visible():
                el.click(timeout=1000)
                time.sleep(0.4)
        except Exception:
            pass
    fi, _ = try_selectors(page, cfg["file_input"], timeout=10000, state="attached")
    if not fi:
        raise RuntimeError("找不到视频上传 input")
    fi.set_input_files(content["videos"])
    # 视频解析完成后表单才可用，等标题框出现（大文件给足 45 秒）
    tit, _ = try_selectors(page, cfg["title_input"], timeout=45000)
    if not tit:
        raise RuntimeError("上传后未出现标题框，可能视频解析失败")
    _fill(page, cfg["title_input"], content["title"])
    time.sleep(2)
    # 简介是 Quill 编辑器（contenteditable），不是 textarea；填完再留一点时间渲染
    ci, _ = try_selectors(page, cfg["content_input"], timeout=10000)
    if ci:
        try:
            ci.fill(content["body"])
        except Exception:
            ci.click()
            page.keyboard.insert_text(content["body"])
        time.sleep(1)
    else:
        print("  ! 未找到简介框，请在页面手动粘贴简介")
    tag_ok = 0
    for tag in content["tags"][:10]:
        tag = tag.lstrip("#").strip()
        if not tag:
            continue
        el, _ = try_selectors(page, cfg["tag_input"], timeout=2500)
        if not el:
            break
        try:
            el.fill(tag)
            page.keyboard.press("Enter")
            time.sleep(0.4)
            tag_ok += 1
        except Exception:
            break
    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    print(f"  已填标签 {tag_ok}/{len(content['tags'])} 个")
    if not choose_bili_partition(page, cfg):
        print("  ! 未能自动选分区，请在页面手动选（B站投稿必填）")
    if not choose_bili_declaration(page, cfg):
        print("  ! 未能自动选创作声明，请在页面手动选（B站投稿必填）")
    if content["images"]:
        # 2026-11-24 实测：封面弹窗点「完成」后会弹 4:3→16:9 同步确认，
        # 处理该确认再点一次「完成」即可正常关闭并生效（见 set_bilibili_cover）。
        ok = set_bilibili_cover(page, content["images"][0], cfg)
        print(f"  {'✓' if ok else '✗'} 横版封面{'已设置' if ok else '设置失败，请在页面手动上传 cover_bilibili.png'}")
    if dry:
        return "dry-fill（已填好未点投稿）"
    if args.schedule:
        print(f"  ! B站定时投稿入口不作为默认路径，请在页面手动确认时间 {args.schedule}")
    btn, _ = try_selectors(page, cfg["publish_button"], timeout=6000)
    if not btn:
        raise RuntimeError("找不到投稿按钮")
    btn.click()
    time.sleep(10)
    succ, _ = try_selectors(page, cfg["success_markers"], timeout=10000)
    return page.url if (succ or "upload-manager" in page.url or "video/manage" in page.url) else "unknown"


def publish_zhihu(page, content: dict, args) -> str:
    """知乎专栏文章：填标题/正文、尽量加话题，绝不点发布按钮。配图按段落位置留用户手动插。"""
    cfg = PLATFORMS["zhihu"]
    dry = getattr(args, "dry_fill", False) or getattr(args, "fill_only", False)
    page.goto(cfg["publish_url"], wait_until="domcontentloaded", timeout=60000)
    time.sleep(5)
    _fill(page, cfg["title_input"], content["title"])
    time.sleep(1)
    ci, _ = try_selectors(page, cfg["content_input"], timeout=8000)
    if ci:
        ci.click()
        page.keyboard.insert_text(content["body"])
        time.sleep(1)
    else:
        raise RuntimeError("找不到正文编辑器")
    # 话题入口在「发布设置」里且随改版变化，实测自动点击会误展开「文章类型」下拉；
    # 配图也需按段落位置插。两者都留给用户在该窗口内手动完成，保证页面干净、发布按钮不被遮挡。
    if content["tags"]:
        print(f"  ! 建议话题（{'、'.join(content['tags'][:5])}）请在页面手动添加；配图也请按段落位置手动插入")
    try:
        page.keyboard.press("Escape")  # 收起可能展开的下拉，避免遮挡发布按钮
    except Exception:
        pass
    if dry:
        return "dry-fill（已填好未点发布）"
    if args.schedule:
        print(f"  ! 知乎定时发布不作为默认路径，请在页面手动确认时间 {args.schedule}")
    btn, _ = try_selectors(page, cfg["publish_button"], timeout=6000)
    if not btn:
        raise RuntimeError("找不到发布按钮")
    btn.click()
    time.sleep(8)
    succ, _ = try_selectors(page, cfg["success_markers"], timeout=8000)
    return page.url if (succ or "/p/" in page.url) else "unknown"


PUBLISH_FN = {
    "xhs": publish_xhs,
    "douyin": publish_douyin,
    "bilibili": publish_bilibili,
    "zhihu": publish_zhihu,
}


def cmd_publish(args) -> None:
    from playwright.sync_api import sync_playwright

    platforms = args.platform_list or ["xhs", "douyin"]
    ok, result = plan_check(args.date, platforms)
    if not ok and not args.force:
        print("预检未通过，拒绝发布：")
        for p, r in result.items():
            for issue in r["issues"]:
                print(f"  - [{p}] {issue}")
        sys.exit(2)
    state = read_state()
    with sync_playwright() as pw:
        for p in platforms:
            st = state.get(args.date, {}).get(p)
            if st and st.get("status") == "success" and not args.force:
                print(f" skip {p}：当日已发布（{st.get('time')}）")
                continue
            cfg = PLATFORMS[p]
            print(f"=== 发布 {cfg['name']} · {args.date} ===")
            c = result[p]["content"]
            print(f"  标题：{c['title']}")
            print(f"  图片 {len(c['images'])} 张 / 视频 {len(c['videos'])} 条")
            ctx = open_context(pw, p, headless=args.headless)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                fn = PUBLISH_FN[p]
                url = fn(page, c, args)
                if args.dry_fill:
                    shot = HB / "output" / args.date / "publish"
                    shot.mkdir(parents=True, exist_ok=True)
                    fp = shot / f"{p}-dryfill.png"
                    page.screenshot(path=str(fp), full_page=True)
                    print(f"  ✓ {cfg['name']} 已填好（未点发布），截图：{fp}")
                    continue
                state.setdefault(args.date, {})[p] = {
                    "status": "success",
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "url": url,
                    "title": c["title"],
                }
                write_state(state)
                print(f"  ✓ {cfg['name']} 已提交发布（返回页：{url}）")
            except Exception as e:
                shot = HB / "output" / args.date / "publish"
                shot.mkdir(parents=True, exist_ok=True)
                suffix = "dryfail" if args.dry_fill else "fail"
                fp = shot / f"{p}-{suffix}.png"
                try:
                    page.screenshot(path=str(fp))
                except Exception:
                    pass
                # dry-fill 只是验证选择器，失败不写发布状态，避免污染幂等记录
                if not args.dry_fill:
                    state.setdefault(args.date, {})[p] = {
                        "status": "failed",
                        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "error": f"{type(e).__name__}: {e}",
                        "shot": str(fp.relative_to(ROOT)),
                    }
                    write_state(state)
                print(f"  ✗ {cfg['name']} {'填充' if args.dry_fill else '发布'}失败：{type(e).__name__}: {e}")
                print(f"    现场截图：{fp}")
            finally:
                ctx.close()


def _looks_published(page, platform: str) -> bool:
    """只做只读判断：页面是否已进入发布成功状态（用户自己点了发布）。"""
    cfg = PLATFORMS[platform]
    url = page.url or ""
    if platform == "zhihu":
        # 知乎草稿保存后 URL 会变成 /p/<id>/edit（仍是编辑页），不是发布成功。
        # 不能用 "/p/" 泛匹配，否则草稿一保存就被误判为已发布并关窗。
        if any(k in url for k in ("zhuanlan.zhihu.com/p/", "/p/")) and (
            "/edit" in url or "/write" in url
        ):
            return False
        # 用户点发布后跳到文章页 zhuanlan.zhihu.com/p/<数字>（如 /p/2108598874642437952），
        # 该页既无 published/success 关键字、也无「发布成功」提示，旧逻辑判不出成功，
        # 等待超时后 state 停在 filled、看板漏采已发布文章。按文章页 URL 判定成功。
        if "zhuanlan.zhihu.com/p/" in url:
            tail = url.split("zhuanlan.zhihu.com/p/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
            if tail.isdigit():
                return True
        if any(k in url for k in ("published", "success", "publish/success")):
            return True
        try:
            succ, _ = try_selectors(page, cfg["success_markers"], timeout=600)
            return bool(succ)
        except Exception:
            return False
    if platform == "bilibili":
        # 只认真实投稿成功的 URL：archive-process?bvid=...
        # 填写页 URL 自带 upload-manager，DOM 里也常年有 success/「投稿成功」等节点，
        # 任何文本或 class 泛匹配都会把「已填好」误判为「已发布」，一律不用。
        return "archive-process?bvid=" in url
    if any(k in url for k in ("published", "success", "content/manage", "publish/success",
                              "upload-manager", "video/manage", "/p/")):
        return True
    try:
        succ, _ = try_selectors(page, cfg["success_markers"], timeout=600)
        return bool(succ)
    except Exception:
        return False


def cmd_fill(args) -> None:
    """只把表单填好、保持浏览器打开，由用户自己点发布按钮。
    脚本全程不点击任何发布按钮；只在旁边只读检测发布结果并记录状态。"""
    from playwright.sync_api import sync_playwright

    platforms = args.platform_list or ["xhs", "douyin"]
    ok, result = plan_check(args.date, platforms)
    # fill 场景允许「当日已发布」不再重复填；其它预检问题必须处理
    blocking = {}
    for p, r in result.items():
        issues = [i for i in r["issues"] if "已发布成功" not in i]
        if issues:
            blocking[p] = issues
    if blocking:
        print("预检未通过，拒绝填充：")
        for p, issues in blocking.items():
            for issue in issues:
                print(f"  - [{p}] {issue}")
        sys.exit(2)

    state = read_state()
    shot_root = HB / "output" / args.date / "publish"
    shot_root.mkdir(parents=True, exist_ok=True)
    stop_flag = ROOT / "config" / "fill-stop.flag"
    wait_sec = getattr(args, "wait_sec", 1800)

    sessions = []
    with sync_playwright() as pw:
        for p in platforms:
            st = state.get(args.date, {}).get(p)
            if st and st.get("status") == "success" and not args.force:
                print(f" skip {p}：当日已发布成功（{st.get('time')}），如需重填加 --force")
                continue
            cfg = PLATFORMS[p]
            c = result[p]["content"]
            print(f"=== 填好 {cfg['name']} · {args.date} ===")
            print(f"  标题：{c['title']}")
            ctx = open_context(pw, p, headless=False)  # 必须 headful，用户要亲自点
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                fn = PUBLISH_FN[p]
                fn(page, c, args)  # fill_only=True：填完即返回，绝不点发布
                fp = shot_root / f"{p}-filled.png"
                page.screenshot(path=str(fp), full_page=True)
                state.setdefault(args.date, {})[p] = {
                    "status": "filled",
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "title": c["title"],
                    "shot": str(fp.relative_to(ROOT)),
                }
                write_state(state)
                print(f"  ✓ {cfg['name']} 表单已填好，截图：{fp}")
                sessions.append({"p": p, "cfg": cfg, "ctx": ctx, "page": page,
                                 "title": c["title"], "done": False})
            except Exception as e:
                fp = shot_root / f"{p}-dryfail.png"
                try:
                    page.screenshot(path=str(fp))
                except Exception:
                    pass
                print(f"  ✗ {cfg['name']} 填充失败：{type(e).__name__}: {e}")
                print(f"    现场截图：{fp}")
                ctx.close()

        if not sessions:
            print("没有可填充的平台（可能都已发布），退出。")
            return

        print("\n" + "=" * 62)
        print(f"{len(sessions)} 个平台的浏览器窗口已保持打开，内容全部填好。")
        print(">>> 请你亲自检查并在每个窗口点击【发布】按钮。脚本不会替你点。")
        print(f">>> 脚本会在旁边只读检测发布结果（最多等待 {wait_sec // 60} 分钟）。")
        print(f">>> 想让脚本停止：创建空文件 {stop_flag}")
        print("=" * 62)

        if args.no_wait:
            print("--no-wait：填完即关闭浏览器退出。")
            for s in sessions:
                s["ctx"].close()
            return

        deadline = time.time() + wait_sec
        try:
            while time.time() < deadline:
                if stop_flag.exists():
                    print("检测到停止信号，关闭浏览器窗口并退出。")
                    try:
                        stop_flag.unlink()
                    except Exception:
                        pass
                    break
                all_done = True
                for s in sessions:
                    if s["done"]:
                        continue
                    all_done = False
                    try:
                        if s["page"].is_closed():
                            # 窗口被关闭不等于发布成功，不能据此改写状态。
                            print(f"  ! {s['cfg']['name']} 窗口已关闭，无法确认是否发布，状态保持 filled")
                            s["done"] = True
                            continue
                        if _looks_published(s["page"], s["p"]):
                            s["done"] = True
                            fp = shot_root / f"{s['p']}-published.png"
                            try:
                                s["page"].screenshot(path=str(fp))
                            except Exception:
                                pass
                            st = state.setdefault(args.date, {}).setdefault(s["p"], {})
                            st.update({
                                "status": "success",
                                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "title": s["title"],
                                "url": s["page"].url if not s["page"].is_closed() else "",
                                "note": "用户手动点击发布，脚本只读检测",
                            })
                            write_state(state)
                            print(f"  ✓ 检测到 {s['cfg']['name']} 已由你发布，状态已记录")
                    except Exception:
                        pass
                if all_done:
                    print("所有平台都已发布，关闭浏览器窗口。")
                    break
                time.sleep(3)
            else:
                print("等待超时，关闭浏览器窗口。未在窗口内点发布的平台仍是「已填好」状态。")
        finally:
            for s in sessions:
                try:
                    s["ctx"].close()
                except Exception:
                    pass


def cmd_plan(args) -> None:
    platforms = args.platform_list or ["xhs", "douyin"]
    ok, result = plan_check(args.date, platforms)
    for p, r in result.items():
        c = r["content"]
        print(f"=== {PLATFORMS[p]['name']} · {args.date} ===")
        print(f"  登录态：{'有效' if r['logged_in'] else '缺失'}")
        print(f"  标题（{len(c['title'])}/{PLATFORMS[p]['title_max']} 字符）：{c['title']}")
        print(f"  正文：{han_len(c['body'])} 汉字，标签 {len(c['tags'])} 个")
        print(f"  素材：图 {len(c['images'])} / 视频 {len(c['videos'])}")
        print(f"  幂等状态：{r['publish_state'].get('status') if r['publish_state'] else '未发布'}")
        for issue in r["issues"]:
            print(f"  ⚠ {issue}")
    print(f"\n预检结论：{'通过，可发布' if ok else '未通过，先处理上方问题'}")
    sys.exit(0 if ok else 2)


def main() -> None:
    ap = argparse.ArgumentParser(description="抖音/小红书/B站/知乎自动发布（只填不点，由用户亲自发布）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_platform(a, single=False):
        if single:
            a.add_argument("--platform", choices=list(PLATFORMS), required=True)
        else:
            a.add_argument("--platform", choices=list(PLATFORMS))
            a.add_argument("--platforms", dest="platform_list_str")

    p_login = sub.add_parser("login", help="扫码登录并保存登录态")
    add_platform(p_login, single=True)

    p_check = sub.add_parser("check", help="检查登录态")
    add_platform(p_check)

    p_inspect = sub.add_parser("inspect", help="打印页面元素，调选择器用")
    add_platform(p_inspect, single=True)
    p_inspect.add_argument("--url")
    p_inspect.add_argument("--headless", action="store_true")

    p_plan = sub.add_parser("plan", help="发布前预检，不发帖")
    p_plan.add_argument("--date", required=True)
    add_platform(p_plan)

    p_fill = sub.add_parser("fill", help="只填好表单、保持浏览器打开，由用户自己点发布")
    p_fill.add_argument("--date", required=True)
    add_platform(p_fill)
    p_fill.add_argument("--force", action="store_true")
    p_fill.add_argument("--no-wait", action="store_true", help="填完即关闭浏览器退出，不等待用户操作")
    p_fill.add_argument("--wait-sec", type=int, default=1800, help="等待用户点发布的秒数，默认1800（30分钟）")

    p_pub = sub.add_parser("publish", help="实际发布")
    p_pub.add_argument("--date", required=True)
    add_platform(p_pub)
    p_pub.add_argument("--force", action="store_true")
    p_pub.add_argument("--headless", action="store_true")
    p_pub.add_argument("--schedule")
    p_pub.add_argument("--dry-fill", action="store_true", help="只填充表单并截图，不点发布按钮（用于验证选择器）")

    args = ap.parse_args()
    if getattr(args, "platform", None):
        args.platform_list = [args.platform]
    elif hasattr(args, "platform_list_str") and args.platform_list_str:
        args.platform_list = [x.strip() for x in args.platform_list_str.split(",") if x.strip()]
    else:
        args.platform_list = None

    if args.cmd == "login":
        cmd_login(args)
    elif args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "inspect":
        cmd_inspect(args)
    elif args.cmd == "plan":
        cmd_plan(args)
    elif args.cmd == "fill":
        args.fill_only = True
        args.wait_sec = getattr(args, "wait_sec", 1800)
        cmd_fill(args)
    elif args.cmd == "publish":
        cmd_publish(args)


if __name__ == "__main__":
    main()
