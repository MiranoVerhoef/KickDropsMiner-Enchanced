"""Fill in Kick's sign-in form in a Chrome the user cannot see (Docker web login).

The password is typed into Kick's own form and not kept anywhere. Every step
returns what the page asks next: "done", "code" (Kick sent a one-time code),
"viewer" (a captcha or something else that needs a person) or "error".
"""

import time

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

LOGIN_BUTTON = "button[data-testid='login']"
USER_FIELD = "input[name='emailOrUsername']"
PASSWORD_FIELD = "input[name='password']"
SUBMIT_BUTTON = "button[data-testid='login-submit']"
COOKIE_ACCEPT = "#onetrust-reject-all-handler, #onetrust-accept-btn-handler"

# Inputs that take a one-time code: a single field, or one box per digit.
CODE_FIELDS = """
const visible = (e) => e.offsetParent !== null && !e.disabled && !e.readOnly;
const root = document.querySelector("[role='dialog']") || document;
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
CODE_PROMPT = """
const root = document.querySelector("[role='dialog']") || document.body;
const lines = (root.innerText || '').split('\\n').map((t) => t.trim()).filter(Boolean);
return lines.find((t) => /code|authenticator|2fa/i.test(t) && t.length < 160 && !/^verify 2fa code$/i.test(t)) || '';
"""

CAPTCHA = """
return !![...document.querySelectorAll('iframe')].find((f) => /captcha|challenge|turnstile|kasada/i.test(f.src || f.title || ''));
"""

MESSAGE = """
const box = document.querySelector("[role='dialog']") || document.body;
const alert = [...box.querySelectorAll("[role='alert'], [aria-live], .text-red-500, [class*='error'], [class*='destructive']")]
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


def _signed_in(driver):
    try:
        return any(c.get("name") == "session_token" and c.get("value") for c in driver.get_cookies())
    except Exception:
        return False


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


def submit_password(driver, user, password):
    """Open Kick's sign-in form and submit the user name or email and password."""
    if "kick.com" not in (driver.current_url or ""):
        driver.get("https://kick.com/")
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
