"""Fill in Kick's sign-in form in a Chrome the user cannot see (Docker web login).

The password is typed into Kick's own form and not kept anywhere. Every step
returns what the page asks next: "done", "code" (Kick sent a one-time code),
"viewer" (a captcha or something else that needs a person) or "error".
"""

import time
import urllib.error
import urllib.parse
import urllib.request

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

LOGIN_BUTTON = "button[data-testid='login']"
USER_FIELD = "input[name='emailOrUsername']"
PASSWORD_FIELD = "input[name='password']"
SUBMIT_BUTTON = "button[data-testid='login-submit']"
COOKIE_ACCEPT = "#onetrust-reject-all-handler, #onetrust-accept-btn-handler"

# Kick's page has more than one [role=dialog]: a hidden privacy-choices panel comes
# first. The sign-in dialog is the last one that is shown.
ROOT = """
const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const dialogs = [...document.querySelectorAll("[role='dialog']")].filter(shown);
const root = dialogs.reverse().find((d) => d.querySelector('input, button')) || document.body;
"""

# Inputs that take a one-time code: a single field, or one box per digit.
CODE_FIELDS = ROOT + """
const visible = (e) => shown(e) && !e.disabled && !e.readOnly;
const inputs = [...root.querySelectorAll('input')].filter(visible)
  .filter((e) => !['emailOrUsername', 'password'].includes(e.name) && e.type !== 'hidden'
    && e.type !== 'checkbox' && e.type !== 'radio' && e.type !== 'search');
const coded = inputs.filter((e) => e.autocomplete === 'one-time-code' || /code|otp|token|2fa/i.test(e.name + ' ' + e.id)
  || e.inputMode === 'numeric' || e.maxLength === 1 || e.maxLength === 6);
if (coded.length) return coded;
// Kick's 2FA step: six plain boxes under a "Verify 2FA Code" heading.
const text = (root.innerText || '').toLowerCase();
const asksCode = /2fa|verification code|authenticator|one-time|verify/.test(text);
const passwordShown = [...document.querySelectorAll("input[name='password']")].some(visible);
return asksCode && !passwordShown ? inputs : [];
"""

# The sentence Kick shows above the code boxes, to repeat it in the web page.
CODE_PROMPT = ROOT + """
const lines = (root.innerText || '').split('\\n').map((t) => t.trim()).filter(Boolean);
return lines.find((t) => /code|authenticator|2fa/i.test(t) && t.length < 160 && !/^verify 2fa code$/i.test(t)) || '';
"""

CAPTCHA = """
return !![...document.querySelectorAll('iframe')].find((f) => /captcha|challenge|turnstile|kasada/i.test(f.src || f.title || ''));
"""

MESSAGE = ROOT + """
const alert = [...root.querySelectorAll("[role='alert'], [aria-live], .text-red-500, [class*='error'], [class*='destructive']")]
  .map((e) => (e.innerText || '').trim()).find((t) => t && t.length < 200);
return alert || '';
"""


def _find(driver, selector):
    for element in driver.find_elements(By.CSS_SELECTOR, selector):
        try:
            if element.is_displayed():
                return element
        except Exception:
            continue
    return None


def _wait_for(driver, selector, seconds):
    end = time.time() + seconds
    while time.time() < end:
        element = _find(driver, selector)
        if element is not None:
            return element
        time.sleep(0.3)
    return None


def _type(element, text):
    element.click()
    element.send_keys(Keys.CONTROL, "a")
    element.send_keys(Keys.DELETE)
    element.send_keys(text)


def _message(driver):
    try:
        return driver.execute_script(MESSAGE) or ""
    except Exception:
        return ""


def _code_prompt(driver):
    try:
        return driver.execute_script(CODE_PROMPT) or ""
    except Exception:
        return ""


_VERIFIED_TOKENS = {}


def _session_token(driver):
    try:
        for cookie in driver.get_cookies():
            if cookie.get("name") == "session_token" and cookie.get("value"):
                return urllib.parse.unquote(cookie["value"])
    except Exception:
        pass
    return ""


def _token_works(token):
    """Ask Kick's API whether a session token is a finished login (not one waiting for 2FA)."""
    known = _VERIFIED_TOKENS.get(token)
    if known is not None and (known[0] or time.time() - known[1] < 3):
        return known[0]  # a working login stays working; a refused one is asked again after 3 s
    from core.api import DROPS_PROGRESS_URL, _LIVE_HEADERS
    headers = {**_LIVE_HEADERS, "Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        with urllib.request.urlopen(urllib.request.Request(DROPS_PROGRESS_URL, headers=headers), timeout=8) as response:
            works = response.status == 200
    except urllib.error.HTTPError as exc:
        works = False if exc.code in (401, 403) else None
    except Exception:
        works = None
    if works is not None:
        _VERIFIED_TOKENS[token] = (works, time.time())
    return works


def _signed_in(driver):
    """Signed in once Kick has set a session token and its API accepts it.

    Kick may set the cookie before the 2FA step is done; that token is refused,
    so the code step is not skipped. If the API cannot be reached, the cookie counts.
    """
    token = _session_token(driver)
    if not token:
        return False
    works = _token_works(token)
    return works is not False


def _after_submit(driver, seconds=20, grace=0):
    """Wait for what Kick asks after a submit (only for sign-in during the first `grace` seconds)."""
    start = time.time()
    end = start + seconds
    while time.time() < end:
        time.sleep(0.8)
        if _signed_in(driver):
            return {"step": "done"}
        if time.time() - start < grace:
            continue
        try:
            if driver.execute_script(CAPTCHA):
                return {"step": "viewer", "message": "Kick wants a captcha solved."}
            if driver.execute_script(CODE_FIELDS):
                return {"step": "code", "message": _message(driver) or _code_prompt(driver) or "Enter the code Kick asks for."}
        except Exception:
            pass
        message = _message(driver)
        if message and _find(driver, PASSWORD_FIELD) is not None and _find(driver, SUBMIT_BUTTON) is not None:
            submit = _find(driver, SUBMIT_BUTTON)
            if submit is not None and submit.is_enabled():
                return {"step": "error", "message": message}
    if _signed_in(driver):
        return {"step": "done"}
    return {"step": "viewer", "message": _message(driver) or "Kick asks for something this page cannot fill in."}


def submit_password(driver, user, password, start_url="https://kick.com/"):
    """Open Kick's sign-in form and submit the user name or email and password.

    start_url is only changed by the end-to-end test, which uses a copy of the form.
    """
    if start_url != "https://kick.com/":
        driver.get(start_url)
    elif "kick.com" not in (driver.current_url or ""):
        driver.get(start_url)
    accept = _wait_for(driver, COOKIE_ACCEPT, 4)
    if accept is not None:
        try:
            accept.click()
        except Exception:
            pass
    if _signed_in(driver):
        return {"step": "done"}
    if _find(driver, USER_FIELD) is None:
        button = _wait_for(driver, LOGIN_BUTTON, 15)
        if button is None:
            return {"step": "viewer", "message": "Kick's sign-in button was not found."}
        button.click()
    user_field = _wait_for(driver, USER_FIELD, 10)
    password_field = _wait_for(driver, PASSWORD_FIELD, 2)
    if user_field is None or password_field is None:
        return {"step": "viewer", "message": "Kick's sign-in form was not found."}
    _type(user_field, user)
    _type(password_field, password)
    submit = _find(driver, SUBMIT_BUTTON)
    if submit is not None:
        submit.click()
    else:
        password_field.send_keys(Keys.ENTER)
    return _after_submit(driver)


def submit_code(driver, code):
    """Type the one-time code Kick sent into its code field(s) and submit."""
    code = "".join(str(code).split())
    fields = driver.execute_script(CODE_FIELDS) or []
    if not fields:
        return {"step": "done"} if _signed_in(driver) else {"step": "viewer", "message": "Kick's code field was not found."}
    if len(fields) > 1:
        # One box per digit: type into the focused box and let the page move on;
        # fill the boxes one by one if it does not.
        fields[0].click()
        for char in code:
            driver.switch_to.active_element.send_keys(char)
            time.sleep(0.05)
        values = "".join(driver.execute_script("return arguments[0].map((e) => e.value || '')", fields) or [])
        if values != code[:len(fields)]:
            for field, char in zip(fields, code):
                field.click()
                field.send_keys(Keys.CONTROL, "a")
                field.send_keys(char)
    else:
        _type(fields[0], code)
    time.sleep(0.8)
    if not _signed_in(driver):
        buttons = [b for b in driver.find_elements(By.CSS_SELECTOR, "[role='dialog'] button, form button")
                   if b.is_displayed() and b.is_enabled()
                   and (b.get_attribute("type") == "submit"
                        or (b.text or "").strip().lower() in ("log in", "login", "inloggen", "verify", "confirm", "submit"))]
        if buttons:
            buttons[-1].click()
        else:
            driver.switch_to.active_element.send_keys(Keys.ENTER)
    result = _after_submit(driver, grace=5)
    if result["step"] == "code":
        result = {"step": "code", "message": _message(driver) or "That code was not accepted. Check it and try again."}
    return result
