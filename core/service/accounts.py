"""Kick accounts: sign-in, renaming, login checks and saved cookies."""
from __future__ import annotations

from core.service.common import *  # noqa: F401,F403  (imports and constants shared by the backend)


class AccountsMixin:
    """Part of WinUIBackend: kick accounts: sign-in, renaming, login checks and saved cookies."""

    def remove_account(self, payload):
        account_id = payload.get("account_id")
        if not account_id:
            return {"ok": False, "error": "Missing account id"}
        with self._lock:
            for item_id, worker in list(self.workers.items()):
                idx = self._find_item_index(item_id)
                if idx is not None and self.config.items[idx].get("account_id") == account_id:
                    self._save_worker_progress(item_id, "account removed")
                    self._ignored_finishes.add(item_id)
                    worker.stop()
                    self.workers.pop(item_id, None)
            self.config.items = [
                item for item in self.config.items
                if item.get("account_id") != account_id
            ]
            self.config.remove_account(account_id)
            self._delete_account_files(account_id)
            self._log(f"Removed account: {account_id}", "Accounts", "")
            return {"ok": True, **self.state()}

    def rename_account(self, payload):
        account_id = payload.get("account_id")
        name = (payload.get("name") or "").strip()
        if not account_id or not name:
            return {"ok": False, "error": "Missing account id or name"}
        with self._lock:
            if not self.config.update_account_name(account_id, name):
                return {"ok": False, "error": "Account not found"}
            self._log(f"Renamed account to {name}", "Accounts", name)
            return {"ok": True, **self.state()}

    def start_login(self, payload):
        account_id = payload.get("account_id")
        login_id = account_id or f"new-{uuid.uuid4().hex}"
        try:
            driver = make_chrome_driver(
                headless=False,
                visible_width=520,
                visible_height=720,
                driver_path=self.config.chromedriver_path,
                extension_path=self.config.extension_path,
                temporary_profile=True,
            )
            try:
                driver.set_window_size(520, 720)
                driver.set_window_position(80, 80)
            except Exception:
                pass
            driver.get("https://kick.com")
            self._login_drivers[login_id] = driver
            threading.Thread(target=lambda: self._accept_cookies_later(driver), daemon=True).start()
            label = self._account_name(account_id) if account_id else "new account"
            self._log(f"Please sign in to Kick for {label}.", "Accounts", label)
            return {"ok": True, "login_id": login_id, "account_id": account_id}
        except Exception as exc:
            return {"ok": False, "error": f"Chrome start failed: {exc}"}

    def finish_login(self, payload):
        login_id = payload.get("login_id") or payload.get("account_id")
        account_id = payload.get("account_id")
        fallback_name = (payload.get("account_name") or "").strip()
        if not login_id:
            return {"ok": False, "error": "Missing login id"}
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        try:
            # Kick's own API first, then the page; else the name typed at sign-in.
            token = kick_login._session_token(driver)
            detected_name = (fetch_kick_username(token=token) if token else None) or self._detect_logged_in_kick_name(driver)
            typed = (getattr(self, "_login_users", {}).get(login_id) or "").strip()
            typed_name = typed.split("@", 1)[0] if "@" in typed else typed
            account_name = detected_name or fallback_name or typed_name
            if not account_name:
                return {"ok": False, "needs_name": True, "error": "Kick username could not be detected."}
            if account_id:
                CookieManager.save_cookies(driver, "kick.com", account_id)
                if detected_name:
                    self.config.set_kick_username(account_id, detected_name)
                # A name chosen with Rename stays; only a re-login of an unnamed account sets it.
                if not self._account_name(account_id) or self._account_name(account_id) == account_id:
                    self.config.update_account_name(account_id, account_name)
                account_name = self._account_name(account_id)
            else:
                account_id = self.config.add_account(account_name, kick_username=detected_name)
                CookieManager.save_cookies(driver, "kick.com", account_id)
            self._login_drivers.pop(login_id, None)
            getattr(self, "_login_users", {}).pop(login_id, None)
            self._log(f"Cookies saved for {account_name}", "Accounts", account_name)
            threading.Thread(target=self._check_accounts, kwargs={"only": account_id}, daemon=True).start()
            return {"ok": True, "account_id": account_id, "account_name": account_name, **self.state()}
        except Exception as exc:
            return {"ok": False, "error": f"Could not save cookies: {exc}"}
        finally:
            if login_id not in self._login_drivers:
                try:
                    driver.quit()
                except Exception:
                    pass

    def login_password(self, payload):
        """Sign in by filling Kick's form with the given user name or email and password."""
        login_id = payload.get("login_id")
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        user = str(payload.get("user") or "").strip()
        password = str(payload.get("password") or "")
        if not user or not password:
            return {"ok": False, "error": "Enter your Kick email or user name and password."}
        self.__dict__.setdefault("_login_users", {})[login_id] = user
        try:
            result = kick_login.submit_password(driver, user, password)
        except Exception as exc:
            result = {"step": "viewer", "message": f"Kick's sign-in form could not be filled in ({type(exc).__name__})."}
        return self._login_step(login_id, payload, result)

    def login_code(self, payload):
        """Enter the one-time code Kick sent during a login_password sign-in."""
        login_id = payload.get("login_id")
        driver = self._login_drivers.get(login_id)
        if driver is None:
            return {"ok": False, "error": "No login session is active"}
        try:
            result = kick_login.submit_code(driver, payload.get("code") or "")
        except Exception as exc:
            result = {"step": "viewer", "message": f"The code could not be entered ({type(exc).__name__})."}
        return self._login_step(login_id, payload, result)

    def _login_step(self, login_id, payload, result):
        if result.get("step") == "done":
            finished = self.finish_login({"login_id": login_id, "account_id": payload.get("account_id"),
                                          "account_name": payload.get("account_name")})
            return {**finished, "step": "done" if finished.get("ok") else "name"}
        return {"ok": True, "login_id": login_id, **result}

    def cancel_login(self, payload):
        login_id = payload.get("login_id") or payload.get("account_id")
        driver = self._login_drivers.pop(login_id, None)
        getattr(self, "_login_users", {}).pop(login_id, None)
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        return {"ok": True}

    def _ensure_cookies(self, item, domain):
        account_id = item.get("account_id") or self.config.default_account_id
        if not account_id:
            self._log_item(item, f"No Kick account connected for {self._drop_title_for_item(item)}")
            self._status = "Account required"
            self._emit_state()
            return False
        if os.path.exists(cookie_file_for_account(domain, account_id)) or os.path.exists(cookie_file_for_account(domain, None)):
            return True
        self._log_item(item, f"No valid cookies for {self._account_name(account_id)}; login required")
        self._status = "Login required"
        self._notify_login_needed(account_id)
        self._emit_state()
        return False

    def _account_check_fields(self, account_id):
        check = getattr(self, "_account_checks", {}).get(account_id) or {}
        return {
            "login_status": check.get("login") or "unknown",
            "streak": check.get("streak"),
            "level": check.get("level"),
            "level_progress": check.get("level_progress"),
            "level_badge": check.get("level_badge") or "",
        }

    def check_accounts(self, _payload=None):
        """Check every account's login (and read streak and level) right away."""
        self._check_accounts()
        return {"ok": True, **self.state()}

    def _check_accounts(self, only=None):
        with self._lock:
            accounts = [(a.get("id"), a.get("name") or a.get("id")) for a in self.config.accounts if a.get("id")]
        changed = False
        for account_id, name in accounts:
            if only and account_id != only:
                continue
            login = check_kick_login(account_id)
            status = "ok" if login is True else "expired" if login is False else "unknown"
            entry = {"login": status, "checked": time.time()}
            if login is True:
                try:
                    entry.update(fetch_kick_profile(account_id))
                except Exception as exc:
                    debug_print(f"DEBUG: Reading streak and level failed: {exc}")
                if not self._kick_username(account_id):
                    username = fetch_kick_username(account_id)
                    if username:
                        with self._lock:
                            self.config.set_kick_username(account_id, username)
            with self._lock:
                before = (self._account_checks.get(account_id) or {}).get("login")
                self._account_checks[account_id] = entry
            changed = True
            if status == "expired" and before != "expired":
                self._log(f"Kick no longer accepts the login of {name}; sign in again on the Accounts page", "Accounts", name)
                self._notify("Kick login needed", f"Sign in again for {name}.", event="login_needed")
            elif status == "ok" and before == "expired":
                self._log(f"Login of {name} works again", "Accounts", name)
        if changed:
            self._emit_state()

    def _account_check_loop(self):
        time.sleep(5)
        while self._running and not self._shutting_down:
            try:
                self._check_accounts()
            except Exception as exc:
                debug_print(f"DEBUG: Account check failed: {exc}")
            for _ in range(int(self.ACCOUNT_CHECK_SECONDS / 5)):
                if self._shutting_down or not self._running:
                    return
                time.sleep(5)

    def _notify_login_needed(self, account_id):
        now = time.monotonic()
        if now - self._last_login_notice.get(account_id, -10_000) < 3600:
            return
        self._last_login_notice[account_id] = now
        self._notify("Kick login needed", f"Sign in again for {self._account_name(account_id)} on the Accounts page.", event="login_needed")

    def _detect_logged_in_kick_name(self, driver):
        endpoints = (
            "https://kick.com/api/v2/user",
            "https://kick.com/api/v1/user",
            "https://web.kick.com/api/v1/user",
            "https://web.kick.com/api/v1/users/me",
        )
        script = """
        const cb = arguments[arguments.length - 1];
        const urls = arguments[0];
        (async () => {
          for (const url of urls) {
            try {
              const res = await fetch(url, {
                credentials: 'include',
                cache: 'no-store',
                headers: { 'Accept': 'application/json' }
              });
              if (!res.ok) continue;
              const text = await res.text();
              if (text) return cb(text);
            } catch (e) {}
          }
          cb('');
        })();
        """
        try:
            driver.set_script_timeout(15)
            text = driver.execute_async_script(script, list(endpoints))
            data = json.loads(text) if text else None
        except Exception:
            data = None
        candidates = []
        if isinstance(data, dict):
            candidates.append(data)
            for key in ("data", "user", "result"):
                if isinstance(data.get(key), dict):
                    candidates.append(data[key])
        for candidate in candidates:
            for key in ("username", "name", "slug", "display_name"):
                value = candidate.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _kick_username(self, account_id):
        for account in self.config.accounts:
            if account.get("id") == account_id:
                return account.get("kick_username") or ""
        return ""

    def _account_name(self, account_id):
        if not account_id:
            return "No account"
        for account in self.config.accounts:
            if account.get("id") == account_id:
                return account.get("name", account_id)
        return account_id

    def _cookies_valid(self, account_id):
        """True when the account has an unexpired Kick session cookie (cached for a minute)."""
        if not account_id:
            return False
        path = cookie_file_for_account("kick.com", account_id)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        now = time.time()
        cached = self._cookie_status_cache.get(path)
        if cached and cached[0] == mtime and now - cached[2] < 60:
            return cached[1]
        valid = False
        try:
            with open(path, "r", encoding="utf-8") as file:
                cookies = json.load(file)
            names = {}
            for cookie in cookies if isinstance(cookies, list) else []:
                if isinstance(cookie, dict) and cookie.get("name"):
                    names[cookie["name"]] = cookie
            session = names.get("session_token")
            if session is not None:
                expiry = session.get("expiry")
                valid = not isinstance(expiry, (int, float)) or expiry > now
            else:
                valid = any(
                    not isinstance(c.get("expiry"), (int, float)) or c["expiry"] > now
                    for c in names.values()
                )
        except Exception:
            valid = False
        self._cookie_status_cache[path] = (mtime, valid, now)
        return valid

    def _delete_account_files(self, account_id):
        """Remove the saved cookies and Chrome profile of a removed account."""
        try:
            account_cookie_dir = os.path.dirname(cookie_file_for_account("kick.com", account_id))
            shutil.rmtree(account_cookie_dir, ignore_errors=True)
        except Exception:
            pass
        try:
            shutil.rmtree(chrome_profile_for_account(account_id), ignore_errors=True)
        except Exception:
            pass
