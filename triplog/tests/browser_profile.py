"""Browser check of adding a passkey in the profile (Playwright, headless
Chromium at phone size with a virtual authenticator). Not part of the pytest
suite (no test_ prefix), run from triplog/:
    python tests/browser_profile.py [--port 5098]

Checks what only a browser can show:
  - a fresh sign-in: the button adds the passkey;
  - a sign-in older than the limit: the button brings the password field
    into view, above the bottom bar, in a marked box;
  - an empty or a wrong password gives a message;
  - the right password adds the passkey.

Exit 0 = clean; exit 1 = error list on stdout.
"""
import os, sys, time, subprocess, tempfile
from playwright.sync_api import sync_playwright

PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 5098
BASE = f"http://localhost:{PORT}"          # localhost: a secure context without TLS
TRIPLOG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROMIUM = os.environ.get("PW_CHROMIUM")
FRESH = 4                                  # seconds a sign-in counts as fresh in this check
PW = "Sup3r!secret"


def start_app(db):
    env = dict(os.environ, SECRET_KEY="smoke", DB_PATH=db, FLASK_DEV="0")
    wrapper = (f"import app; app._check_setup(); import blueprints.passkeys as p; p.FRESH_LOGIN_SECONDS = {FRESH}; "
               f"from waitress import serve; serve(app.app, host='127.0.0.1', port={PORT}, threads=8)")
    p = subprocess.Popen([sys.executable, "-c", wrapper], cwd=TRIPLOG, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import urllib.request
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{BASE}/healthz", timeout=1); return p
        except Exception:
            time.sleep(0.5)
    p.kill(); raise RuntimeError("App did not come up")


def main():
    db = tempfile.mktemp(suffix=".db")
    app = start_app(db)
    errors = []

    def check(ok, what):
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            errors.append(what)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
            ctx = browser.new_context(**pw.devices["iPhone 13"])
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            # the server answers 403 on purpose while it waits for the password
            page.on("console", lambda m: errors.append(f"console: {m.text}")
                    if m.type == "error" and "status of 403" not in m.text else None)
            cdp = ctx.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            auth = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                "hasUserVerification": True, "isUserVerified": True,
                "automaticPresenceSimulation": True}})["authenticatorId"]

            def keys():
                return page.locator("#pkList .pk-item").count()

            def in_view(sel):
                # inside the window and not under the bottom bar
                return page.evaluate("""sel => {
                  const r = document.querySelector(sel).getBoundingClientRect();
                  const x = r.left + r.width / 2, y = r.top + r.height / 2;
                  if (r.top < 0 || r.bottom > innerHeight) return false;
                  const top = document.elementFromPoint(x, y);
                  return !!top && document.querySelector(sel).contains(top);
                }""", sel)

            page.goto(f"{BASE}/setup")
            page.fill('input[name="username"]', "admin")
            page.fill('input[name="password"]', PW)
            page.fill('input[name="password_confirm"]', PW)
            page.click('button[type="submit"]')
            page.wait_for_load_state()

            def profile(expected_status):
                # Await the real response before tapping, including on slow workers.
                with page.expect_response(f"{BASE}/api/passkeys/register/begin") as options:
                    page.goto(f"{BASE}/profile")
                options.value.finished()
                check(options.value.status == expected_status, f"registration options: {options.value.status}")

            # 1. fresh sign-in: one tap adds the passkey
            profile(200)
            page.fill("#pkLabel", "Phone")
            page.tap("#pkAddBtn")
            page.locator("#pkList .pk-item").first.wait_for(timeout=15000)
            check(keys() == 1, f"fresh sign-in: passkey added ({keys()})")
            check(page.input_value("#pkLabel") == "", "name field cleared")

            # 2. the sign-in is old: the tap shows the password field
            cdp.send("WebAuthn.clearCredentials", {"authenticatorId": auth})   # as if on another device
            time.sleep(FRESH + 1)
            profile(403)
            page.fill("#pkLabel", "Second")
            page.tap("#pkAddBtn")
            page.wait_for_timeout(1500)           # smooth scrolling
            check(in_view("#pkReauthInput"), "password field in view, not under the bottom bar")
            check(in_view("#pkReauthBtn"), "confirm button in view")
            check(page.evaluate("getComputedStyle(document.getElementById('pkReauth')).borderTopStyle") == "solid",
                  "the password box is marked")
            if "--shot" in sys.argv:
                page.screenshot(path=sys.argv[sys.argv.index("--shot") + 1])

            # 3. nothing typed, then a wrong password: a message each time
            page.tap("#pkReauthBtn")
            page.wait_for_timeout(300)
            check(page.inner_text("#pkMsg") != "", "empty field: " + page.inner_text("#pkMsg"))
            page.fill("#pkReauthInput", "wrong")
            page.tap("#pkReauthBtn")
            page.locator("#pkReauthBtn:enabled").wait_for(timeout=15000)
            page.locator("#pkMsg:not(:empty)").wait_for(timeout=15000)
            check(page.inner_text("#pkMsg") != "" and keys() == 1, "wrong password: " + page.inner_text("#pkMsg"))

            # 4. the right password adds the passkey
            page.fill("#pkReauthInput", PW)
            page.tap("#pkReauthBtn")
            page.locator("#pkList .pk-item").nth(1).wait_for(timeout=15000)
            check(keys() == 2, f"right password: passkey added ({keys()})")
            check(not page.evaluate("document.getElementById('pkReauth').classList.contains('open')"),
                  "password field closed again")
            browser.close()
    finally:
        app.terminate()
        try:
            os.unlink(db)
        except OSError:
            pass
    if errors:
        print("\n".join(["", "ERRORS:"] + errors)); sys.exit(1)
    print("clean")


if __name__ == "__main__":
    main()
