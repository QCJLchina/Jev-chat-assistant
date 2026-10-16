"""Regression coverage for update progress and asynchronous UI interlocks."""
from __future__ import annotations

import os

from playwright.sync_api import expect, sync_playwright


FRONTEND_URL = os.environ.get("JEV_FRONTEND_URL", "http://127.0.0.1:5173")


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, channel=os.environ.get("JEV_BROWSER_CHANNEL") or None)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""
                const state = {
                  revision: 0, phase: 'idle', status: '', error: '', preview: [],
                  analysis: null, suggestions: [], language: 'zh-CN',
                  resolved_language: 'zh-CN', version: 'test',
                  chat_rect: {left: 0, top: 0, right: 800, bottom: 600},
                  selection_mode: 'screen', jev_key_configured: true,
                  relationship: '朋友', allowed_titles: [], profiles: [],
                  active_model_id: '', reply_preferences: {}, retryable_stages: [],
                };
                window.__calls = {check: 0, download: 0, apply: 0};
                window.__setProgress = (phase, status) => {
                  Object.assign(state, {phase, status, revision: state.revision + 1});
                };
                window.pywebview = {api: {
                  get_state: async () => structuredClone(state),
                  get_progress: async () => structuredClone(state),
                  check_for_updates: () => {
                    window.__calls.check++;
                    return new Promise(resolve => { window.__finishCheck = () => resolve({
                      update_available: true, installable: true, latest_version: '9.0.0',
                    }); });
                  },
                  download_update: () => {
                    window.__calls.download++;
                    return new Promise(resolve => { window.__finishDownload = ok => {
                      if (ok) window.__setProgress('updating', 'Downloading 42%');
                      resolve(ok ? {ok: true} : {ok: false, error: 'Download rejected'});
                    }; });
                  },
                  cancel_update: async () => {
                    window.__setProgress('idle', 'Cancelled'); return {ok: true};
                  },
                  apply_update: () => {
                    window.__calls.apply++;
                    return new Promise(resolve => { window.__finishApply = () => resolve({ok: true}); });
                  },
                  set_language: () => new Promise(resolve => {
                    window.__finishLanguage = () => resolve({language: 'zh-CN', resolved_language: 'zh-CN'});
                  }),
                }};
            """)
            page.goto(FRONTEND_URL, wait_until="networkidle")
            settings = page.get_by_role("button", name="设置", exact=True)
            settings.click()
            check = page.get_by_role("button", name="检查更新", exact=True)
            check.click()
            expect(check).to_be_disabled()
            settings.click()
            expect(page.locator(".analyze-button")).to_be_disabled()
            settings.click()
            page.evaluate("window.__finishCheck()")
            expect(check).to_be_enabled()
            assert page.evaluate("window.__calls.check") == 1

            # Language requests also participate in the shared busy lock.
            page.locator("#interface-language").select_option("system")
            expect(check).to_be_disabled()
            settings.click()
            expect(page.locator(".analyze-button")).to_be_disabled()
            settings.click()
            page.evaluate("window.__finishLanguage()")
            expect(check).to_be_enabled()

            download = page.get_by_role("button", name="下载更新", exact=True)
            download.click()
            expect(download).to_be_disabled()
            settings.click()
            expect(page.locator(".analyze-button")).to_be_disabled()
            settings.click()
            # A bridge error response must release the request lock.
            page.evaluate("window.__finishDownload(false)")
            expect(download).to_be_enabled()
            download.click()
            page.evaluate("window.__finishDownload(true)")
            expect(page.locator(".update-progress-fill")).to_have_attribute("style", "width: 42%;")
            page.evaluate("window.__setProgress('updating', 'Downloading 78%')")
            expect(page.locator(".update-progress-fill")).to_have_attribute("style", "width: 78%;")
            page.get_by_role("button", name="取消", exact=True).click()
            expect(download).to_be_visible()
            expect(download).to_be_enabled()
            expect(page.locator(".update-progress-fill")).to_have_count(0)

            download.click()
            page.evaluate("window.__finishDownload(true)")
            expect(page.locator(".update-progress-fill")).to_have_attribute("style", "width: 42%;")
            page.evaluate("window.__setProgress('updateReady', 'Ready')")
            apply = page.locator("button").filter(has_text="重启")
            expect(apply).to_be_visible()
            apply.click()
            expect(apply).to_be_disabled()
            page.evaluate("window.__finishApply()")
            expect(apply).to_be_enabled()
            assert page.evaluate("window.__calls.apply") == 1
            assert not errors, errors
            print("Update UI smoke passed: progress, request locks, language lock and error recovery")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
