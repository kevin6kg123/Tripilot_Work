"""Read-only acceptance test. Run with Python 3.11 + Playwright and installed Edge."""
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import sync_playwright

BASE = "https://www.geolearn.help/Tripilot/"


def check(browser, width, height):
    page = browser.new_page(viewport={"width": width, "height": height}, locale="zh-CN")
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(45000)
    page.goto(BASE, wait_until="domcontentloaded")
    links = page.locator("article a").evaluate_all("a => a.map(i=>i.href.split('?')[0])")
    assert links == ["https://github.com/kevin6kg123/Tripilot_Work",
                     BASE+"media/Tripilot.pdf", BASE+"app/", BASE+"media/Tripilot.mp4"]
    page.get_by_text("在线体验", exact=True).click()
    page.get_by_text("模板中心", exact=True).click()
    page.locator(".replayButton").click()
    page.locator(".demoMap .amap-marker").first.wait_for()
    page.get_by_text("看结果", exact=True).click()
    assert "7 / 7" in page.locator(".demoFlow .modeRow").inner_text()
    page.get_by_text("返程试算", exact=True).click()
    page.locator(".demoTrial input").fill("90")
    assert "超时 30" in page.locator(".demoTrial strong").inner_text()
    page.get_by_text("打开工作台 →", exact=True).click()
    page.locator(".workbench").wait_for()
    if page.locator(".diagram.compact").count():
        page.locator(".foldToggle").click()
    page.locator(".diagram-handle").first.press("ArrowLeft")
    assert "余 75" in page.locator(".return-ticket").inner_text()
    page.get_by_text("撤回", exact=True).click()
    page.get_by_text("行程文件", exact=True).click()
    with TemporaryDirectory() as folder:
        with page.expect_download() as result:
            page.get_by_text("交互行程 · HTML", exact=True).click()
        file = Path(folder)/"trip.html"
        result.value.save_as(file)
        offline = browser.new_page()
        offline.context.set_offline(True)
        offline.goto(file.as_uri())
        assert "还剩 60" in offline.locator("output").inner_text()
        offline.locator("input").fill("90")
        assert "超时 30" in offline.locator("output").inner_text()
        offline.close()
    page.keyboard.press("Escape")
    page.get_by_text("进入出行模式", exact=True).click()
    page.locator(".departure").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    page.close()
    print("PASS", width, height)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for size in [(1440, 940), (390, 844)]:
            check(browser, *size)
        browser.close()
