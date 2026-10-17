"""Synthetic browser regression for new-session isolation and progress UX.

Requires a running Vite server. No real chat, clipboard, credentials or services.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from ui_context_binding_smoke import MOCK, ROOT

EXPERIENCE = r"""
(() => {
 const api = window.pywebview.api, fixture = window.__contextSmoke;
 const originalGet = api.get_progress;
 fixture.copies = [];
 api.copy_text = async text => {fixture.copies.push(text); return {ok:true};};
 api.reset_session = async () => {
   fixture.calls.push({method:'reset_session'});
   fixture.patch({phase:'idle', status:'Ready', error:'', task_id:null, input_source:null,
     review_id:null,review_messages:[],preview:[],analysis:null,suggestions:[],context_stats:null,
     failed_stage:null,retryable_stages:[],reply_histories:[],reply_revision:0,ranking_valid:false,
     stage_timings:{},active_stage:null,active_stage_elapsed_ms:0});
   return {ok:true,...await originalGet()};
 };
 const originalState = api.get_state;
 api.get_state = async () => ({...await originalState(), stage_timings:{},active_stage_elapsed_ms:0});
})();
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:5173')
    parser.add_argument('--report-dir', type=Path, required=True)
    args = parser.parse_args()
    args.report_dir.mkdir(parents=True, exist_ok=False)
    result = {'synthetic_only': True, 'cases': []}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.environ.get('JEV_BROWSER_CHANNEL', 'msedge'), headless=True)
        try:
            for language in ('zh-CN', 'en', 'fr', 'ru', 'ja', 'ko'):
                catalog = json.loads((ROOT / 'windows/locales' / f'{language}.json').read_text(encoding='utf-8'))
                for width, height in ((980, 760), (760, 620)):
                    page = browser.new_page(viewport={'width': width, 'height': height})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.add_init_script(MOCK + EXPERIENCE + f"window.__contextSmoke.patch({{language:{json.dumps(language)},resolved_language:{json.dumps(language)}}});")
                    page.goto(args.url, wait_until='networkidle')
                    page.get_by_role('button', name=catalog['feature.inputText'], exact=True).click()
                    page.locator('#analysis-text').fill('other: Synthetic greeting')
                    page.get_by_role('button', name=catalog['context.supplement'], exact=True).click()
                    page.locator('#context-prior-text').fill('me: Earlier synthetic message')
                    page.locator('#context-background').fill('Synthetic background')
                    page.get_by_role('button', name=catalog['session.new'], exact=True).click()
                    expect(page.locator('.session-confirm')).to_be_visible()
                    page.locator('.session-confirm').get_by_role('button', name=catalog['common.cancel'], exact=True).click()
                    expect(page.locator('#analysis-text')).to_have_value('other: Synthetic greeting')
                    page.get_by_role('button', name=catalog['session.new'], exact=True).click()
                    page.locator('.session-confirm').get_by_role('button', name=catalog['session.new'], exact=True).click()
                    expect(page.locator('#analysis-text')).to_have_value('')
                    expect(page.locator('#context-prior-text')).to_have_value('')
                    expect(page.locator('#context-background')).to_have_value('')
                    assert page.evaluate("window.__contextSmoke.calls.filter(x=>x.method==='reset_session').length") == 1
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(args.report_dir / f'session-{language}-{width}.png'), full_page=True)
                    assert not errors, errors
                    result['cases'].append(f'{language}-{width}')
                    page.close()
            page = browser.new_page(viewport={'width': 980, 'height': 760})
            page.add_init_script(MOCK + EXPERIENCE + r"""
              window.__contextSmoke.patch({phase:'ranking',task_id:'old-task',input_source:'text',
                suggestions:[{text:'Synthetic ready candidate',probability:null,confidence:null,recommended:false}],
                stage_timings:{generating:1234},active_stage:'ranking',active_stage_elapsed_ms:500});
              const oldPoll = window.pywebview.api.get_progress;
              window.pywebview.api.get_progress = async () => {
                const stale = await oldPoll();
                return new Promise(resolve => {window.__contextSmoke.releasePoll = () => {
                  resolve(stale);window.__contextSmoke.released = true;
                };});
              };
            """)
            page.goto(args.url, wait_until='networkidle')
            page.wait_for_function('() => Boolean(window.__contextSmoke.releasePoll)')
            expect(page.locator('.suggestion-list')).to_contain_text('Synthetic ready candidate')
            page.locator('.copy-button').click()
            assert page.evaluate('window.__contextSmoke.copies') == ['Synthetic ready candidate']
            page.get_by_role('button', name='New conversation', exact=True).click()
            page.locator('.session-confirm').get_by_role('button', name='New conversation', exact=True).click()
            expect(page.locator('.suggestion-item')).to_have_count(0)
            page.evaluate('window.__contextSmoke.releasePoll()')
            page.wait_for_function('window.__contextSmoke.released')
            expect(page.locator('.suggestion-item')).to_have_count(0)
            expect(page.locator('.cancel-analysis')).to_have_count(0)
            result['stale_poll_and_copy_during_ranking'] = 'passed'
            page.close()
            result['status'] = 'passed'
        finally:
            browser.close()
            (args.report_dir / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
