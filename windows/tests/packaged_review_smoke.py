"""Launch the real built EXE with isolated settings and synthetic text.

Exercises review, intent controls, empty validation, discard and transaction
blocking. No valid conversation is submitted to analysis services. Existing
credential entries are not modified; the app may read its configured key status.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

from playwright.sync_api import expect, sync_playwright
import desktop_features_smoke as helpers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True, type=Path)
    parser.add_argument("--exe", type=Path, default=helpers.ROOT / "dist/Jev对话助手/Jev对话助手.exe")
    args = parser.parse_args()
    version = json.loads((helpers.ROOT / "windows/frontend/package.json").read_text("utf-8"))["version"]
    reports = args.report_dir.resolve()
    reports.mkdir(parents=True, exist_ok=False)
    profile = reports / "appdata"
    folder = profile / "JevChatAssistant"
    folder.mkdir(parents=True)
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from PIL import Image, ImageDraw, ImageFont
    received = []

    class LocalVision(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(request["messages"][-1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "Test picture"}}]}).encode())

    server = HTTPServer(("127.0.0.1", 0), LocalVision)
    Thread(target=server.serve_forever, daemon=True).start()
    profile_id = "vision-fixture-" + str(server.server_port)
    model = {"id": profile_id, "name": "Local vision", "model": "fixture",
             "base_url": f"http://127.0.0.1:{server.server_port}/v1", "protocol": "openai-chat"}
    (folder / "settings.json").write_text(json.dumps({"language": "en", "model_profiles": [model],
        "active_model_id": profile_id, "selection_mode": "screen", "chat_rect": None}), encoding="utf-8")
    exe = args.exe.resolve()
    assert exe.is_file()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not any(w in k.upper() for w in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))}
    env.update(APPDATA=str(profile), LOCALAPPDATA=str(profile / "local"),
        WEBVIEW2_USER_DATA_FOLDER=str(reports / "browser"),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={port} --remote-debugging-address=127.0.0.1 --disable-background-networking")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    result = {"status": "running", "executable": str(exe), "valid_chat_submitted": False}
    process = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, startupinfo=startup)
    def endpoint():
        if process.poll() is not None:
            raise AssertionError(f"Executable exited: {process.returncode}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
                return json.load(response)["webSocketDebuggerUrl"]
        except (OSError, ValueError):
            return None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(helpers.wait_for(endpoint, 45))
            page = browser.contexts[0].pages[0]
            page.wait_for_load_state("networkidle")
            page.wait_for_function("window.pywebview?.api?.submit_review")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            expect(page.locator(".version-pill")).to_have_text(f"v{version}")
            panel = page.locator(".personal-panel")
            panel.locator("summary").click()
            page.locator("#contact-name").fill("Contact fixture")
            page.locator("#contact-notes").fill("Synthetic private note")
            expect(page.locator("#contact-notes")).to_have_value("Synthetic private note")
            page.locator("#contact-save").click()
            expect(page.locator("#contact-delete")).to_be_visible()
            expect(page.locator("#contact-notes")).to_have_value("Synthetic private note")
            assert b"Synthetic private note" not in (folder / "contacts.dat").read_bytes()
            for phrase in ("Picnic tomorrow", "payment"):
                path = reports / f"{phrase}.png"
                with Image.new("RGB", (660, 144), "white") as image:
                    ImageDraw.Draw(image).text((20, 16), phrase, font=ImageFont.truetype("arial.ttf", 64), fill="black")
                    image.save(path)
                page.locator("#vision-file").set_input_files(path)
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#vision-send").click()
                if phrase == "payment":
                    expect(page.locator(".toast-message")).to_contain_text("transaction keyword", timeout=30000)
                else:
                    expect(page.locator("#vision-text")).to_have_value("Test picture", timeout=30000)
                assert received == [True]
            page.locator("#mask").check()
            page.locator("#mask-terms").fill("Synthetic")
            page.locator("#imitate").check()
            page.locator("#summarize").check()
            page.get_by_role("button", name="Paste text", exact=True).click()
            page.locator("#analysis-text").fill("me: Synthetic hello\nother: Synthetic greeting")
            page.locator(".analyze-button").click()
            expect(page.locator(".review-panel")).to_be_visible()
            assert page.evaluate("window.pywebview.api.get_progress(-1)")["analysis"] is None
            preview = page.locator(".outgoing-preview")
            preview.locator("summary").click()
            expect(preview).to_contain_text("[…] private note")
            assert "Synthetic" not in preview.inner_text()
            result["dpapi_mask_ocr_and_loopback_vision"] = "passed"
            oversized = page.evaluate("""async () => {
                const before = await window.pywebview.api.get_progress(-1);
                const result = await window.pywebview.api.submit_review({review_id:before.review_id,
                    messages:[{side:'other',text:' '.repeat(200001)}]});
                const after = await window.pywebview.api.get_progress(-1);
                return {result, unchanged:before.review_id===after.review_id, analysis:after.analysis};
            }""")
            assert oversized['result']['ok'] is False
            assert oversized['result']['error_message']['key'] == 'review.capacityExceeded'
            assert oversized['unchanged'] and oversized['analysis'] is None
            result['oversized_draft_kept_without_analysis'] = 'passed'
            page.locator("#reply-intent").select_option("clarify")
            expect(page.locator("#reply-intent")).to_have_value("clarify")
            page.locator("#review-text-0").fill("Corrected synthetic hello")
            page.locator("#review-side-0").select_option("other")
            page.screenshot(path=str(reports / "packaged-review.png"), full_page=True)
            # Delete everything: confirmation is disabled, without contacting Jev.
            page.locator(".review-row").nth(1).get_by_role("button", name="Delete", exact=True).click()
            page.locator(".review-row").nth(0).get_by_role("button", name="Delete", exact=True).click()
            expect(page.get_by_role("button", name="Confirm and analyze", exact=True)).to_be_disabled()
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator(".review-panel").get_by_role("button", name="Cancel", exact=True).click()
            expect(page.locator(".review-panel")).not_to_be_visible()
            page.locator("#analysis-text").fill("other: 请转账\nother: Synthetic greeting")
            page.locator(".analyze-button").click()
            expect(page.locator(".review-panel")).to_be_visible()
            page.locator(".review-row").nth(0).get_by_role("button", name="Delete", exact=True).click()
            # Preview rejects even an edited draft if the original contained a transaction.
            expect(page.locator("#review-text-0")).to_have_value("Synthetic greeting")
            expect(page.locator(".toast-message")).to_contain_text("transaction keyword")
            expect(page.get_by_role("button", name="Confirm and analyze", exact=True)).to_be_disabled()
            blocked = page.evaluate("""async () => {
                const state = await window.pywebview.api.get_progress(-1)
                return window.pywebview.api.submit_review({review_id:state.review_id,
                    messages:[{side:'other', text:'Synthetic greeting'}]})
            }""")
            assert not blocked["ok"] and blocked["error_message"]["key"] == "error.sensitive"
            state = page.evaluate("window.pywebview.api.get_progress(-1)")
            assert state["analysis"] is None and state["suggestions"] == [] and state["review_id"]
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator(".top-actions .button").click()
            for name in ("welcome", "model", "messages", "judgment"):
                page.locator(f"#module-{name}").uncheck()
                expect(page.locator(f"#module-{name}")).to_be_enabled()
            hidden = {name: False for name in ("welcome", "model", "messages", "judgment")}
            saved = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
            assert saved["module_visibility"] == hidden
            invalid = page.evaluate("window.pywebview.api.set_module_visibility({review:false})")
            assert invalid["ok"] is False
            page.locator(".back-button").click()
            for selector in (".welcome-row", ".model-card", ".messages-card", ".judgement-card", ".results-grid"):
                expect(page.locator(selector)).to_have_count(0)
            for selector in (".input-source-panel", ".analysis-card", ".suggestions-section"):
                expect(page.locator(selector)).to_be_visible()
            page.reload(wait_until="networkidle")
            expect(page.locator(".model-card")).to_have_count(0)
            page.locator(".top-actions .button").click()
            page.get_by_role("button", name="Show all modules", exact=True).click()
            expect(page.locator("#module-messages")).to_be_checked()
            page.locator(".back-button").click()
            expect(page.locator(".messages-card")).to_be_visible()
            result["module_visibility_persist_restore_core_protection"] = "passed"
            page.evaluate("window.pywebview.api.set_language('zh-CN')")
            page.reload(wait_until="networkidle")
            panel.locator("summary").click()
            expect(page.locator("#contact-select option")).to_have_count(2)
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#contact-select").select_option(index=1)
            expect(panel).not_to_have_attribute("open", "")
            panel.locator("summary").click()
            expect(page.locator("#contact-notes")).to_have_value("Synthetic private note")
            page.locator("#contact-name").fill("小林")
            page.locator("#contact-notes").fill("周六一起去公园野餐，记得带相机。")
            page.locator("#contact-relation").fill("大学同学")
            page.locator("#contact-tone").fill("轻松自然，偶尔用表情")
            page.locator("#mask").check()
            page.locator("#imitate").check()
            page.locator("#summarize").check()
            page.locator("#contact-save").click()
            expect(page.locator("#contact-select option").nth(1)).to_have_text("小林")
            expect(page.locator("#contact-notes")).to_have_value("周六一起去公园野餐，记得带相机。")
            expect(page.locator(".toast-message")).not_to_be_visible(timeout=8000)
            panel.evaluate("el => el.scrollIntoView({block: 'start'})")
            panel.screenshot(path=str(reports / "profile.png"))
            assert not errors, errors
            result.update(status="passed", version=version, review_edit_intent_empty_discard="passed",
                          original_transaction_guard="passed")
    except BaseException as exc:
        result.update(status="failed", error=repr(exc))
        raise
    finally:
        server.shutdown()
        server.server_close()
        helpers.stop(process)
        (reports / "results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
