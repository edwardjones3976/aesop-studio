"""Opt-in Studio browser qualification. Disposable data, no owner projects."""
import gc
import json
import os
import tempfile
import threading
from pathlib import Path

from tools.ui_qa import sync_playwright
from aesop_studio.server import make_server
from aesop_studio.comparison import history


def demo(folder, browser):
    data, root = folder / "data", folder / "project"
    root.mkdir()
    os.environ["AESOP_OPENAI_KEY_FILE"] = str(folder / "absent")
    pair=os.environ.get("CHECK_DESK_PAIR","snapshot,delta").split(",")
    for pass_no in range(2):
        srv = make_server(str(data), 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        page = browser.new_page(viewport={"width": 1366, "height": 850})
        page.set_default_timeout(5500)
        try:
            if not pass_no:
                pid = srv.app.svc.create_project("Bid Whist", str(root), "simulated")["id"]
            page.goto(f"http://127.0.0.1:{srv.app.port}/login?code={srv.app.login_code}")
            page.get_by_text("Bid Whist", exact=True).first.click()
            page.locator("#arenaBtn").click()
            panel = page.locator(".reconnect")
            panel.locator("summary").first.click()
            if not pass_no:
                for label,name in zip(["A","B"],pair):
                    panel.get_by_label("Candidate "+label).select_option(name)
                panel.get_by_text("Run through Desk Code").click()
                panel.get_by_text("Choose "+pair[0]).wait_for(timeout=20000)
                panel.get_by_text("Choose "+pair[0]).click()
                panel.get_by_text("Clear selection").wait_for()
            else:
                panel.get_by_text("Clear selection").wait_for()
                assert history(srv.app.store, pid)["entries"][0]["selected"] == pair[0]
                panel.get_by_text("Compare saved source").click()
                panel.locator("pre").first.wait_for()
                assert "function recover" in panel.locator("pre").first.inner_text()
                chosen=history(srv.app.store,pid)["entries"][0]["id"]
                for width in (1366,390):
                    page.set_viewport_size({"width":width,"height":850})
                    assert panel.evaluate("e=>e.scrollWidth-e.clientWidth") == 0
                panel.get_by_text("Clear selection").click()
                panel.get_by_text("selected none", exact=False).first.wait_for()
                panel.get_by_text("Decision history and source hashes").click()
                panel.get_by_text("Restore #"+str(chosen),exact=True).click()
                panel.get_by_text("Clear selection").wait_for()
                assert history(srv.app.store,pid)["entries"][0]["selected"]==pair[0]
            print(json.dumps(history(srv.app.store, pid)["entries"][0]))
        finally:
            page.close()
            srv.shutdown()
            srv.server_close()
            srv.app.store.close()
            srv.app._instance_lock.close()
            gc.collect()


if __name__ == "__main__":
    assert os.environ.get("CHECK_DESK_LIVE") == "1"
    os.environ.update(AESOP_SIMULATED_ROUTE="1", AESOP_PROBE_OFFLINE="1")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            demo(Path(tmp), browser)
        finally:
            browser.close()
