"""Optional playback and controls test. Use a Chromium build with H.264 support."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
url = (root / 'examples/blender/index.html').as_uri()
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_BIN'))
    for width, height in [(1366, 900), (375, 740)]:
        page = browser.new_page(viewport={'width': width, 'height': height})
        issues = []
        page.on('pageerror', lambda e: issues.append(str(e)))
        page.on('request', lambda r: issues.append(r.url) if not r.url.startswith('file:') else None)
        page.goto(url)
        for name, length in [('martim', 22.4), ('bento', 6)]:
            page.click(f'button[data-person="{name}"]')
            page.wait_for_function("document.querySelector('video').readyState >= 1", timeout=15000)
            assert abs(page.locator('video').evaluate('v=>v.duration') - length) < .05
            page.locator('video').evaluate('v=>v.play()')
            page.wait_for_function("document.querySelector('video').currentTime > 0.05")
            page.locator('video').evaluate('v=>v.pause()')
            for i in range(6):
                page.select_option('#angle', str(i))
                page.evaluate("Promise.all(Array.from(document.images, el=>el.decode()))")
                assert page.is_hidden('#error')
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                images = page.evaluate("""Array.from(document.images, i => [
                    i.naturalWidth,i.naturalHeight,i.clientWidth,i.clientHeight,i.src])""")
                assert images[0][:2] == images[1][:2]
                assert images[0][-1] != images[1][-1] and '/'+name+'/' in images[1][-1]
                for w,h,cw,ch,_ in images:
                    assert cw > 120 and abs(cw/ch - w/h) < .01
            page.click('#next')
            assert page.input_value('#angle') == '0'
            page.keyboard.press('ArrowLeft')
            assert page.input_value('#angle') == '5'
            page.click('#prev')
            assert page.input_value('#angle') == '4'
            page.click('#wipe')
            box = page.locator('#stage').bounding_box()
            page.mouse.click(box['x']+.3*box['width'], box['y']+box['height']/2)
            assert abs(int(page.input_value('#split'))-30) <= 1
            page.focus('#split')
            old = int(page.input_value('#split'))
            page.keyboard.press('ArrowRight')
            assert int(page.input_value('#split')) == old+1
            assert page.input_value('#angle') == '4'
            page.click('#pair')
            assert page.is_hidden('#slider')
            if page.is_visible('#expand'):
                page.click('#expand')
                page.wait_for_function('!!document.fullscreenElement')
                page.click('#expand')
                page.wait_for_function('!document.fullscreenElement')
            assert not issues, issues
        page.close()
        print('PASS',width,'12 pairs, two videos, view selection, keyboard and wipe')
    browser.close()
