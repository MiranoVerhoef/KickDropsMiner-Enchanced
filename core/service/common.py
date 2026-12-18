"""Imports and constants shared by the backend modules (WinUIBackend and its mixins)."""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from core import (
    Config,
    CookieManager,
    StreamWorker,
    make_chrome_driver,
    claim_available_drops,
    fetch_drops_campaigns_and_progress,
    fetch_drops_progress,
)
from core import kick_login
from core import kick_viewer
from core.light_worker import LightStreamWorker
from core.browser import accept_kick_cookies, cleanup_temp_profiles
from core import notify
from core.api import (
    claimable_rewards,
    kick_live_status_by_api,
    claim_reward_cases,
    check_kick_login,
    fetch_kick_profile,
    fetch_kick_username,
    reward_challenge_remaining,
    reward_challenge_title,
    fetch_top_live_channels,
    fetch_category_live_channels,
    resolve_category_id,
    readable_prize,
    normalize_channel_url,
    kick_api_request,
    DROPS_PROGRESS_URL,
)
from utils.helpers import (
    DATA_DIR,
    chrome_profile_for_account,
    cookie_file_for_account,
    debug_print,
    domain_from_url,
    set_debug_config,
)

DROPS_CACHE_FILE = os.path.join(DATA_DIR, "winui_drops_cache.json")
REWARD_HISTORY_FILE = os.path.join(DATA_DIR, "reward_history.json")
REWARD_HISTORY_LIMIT = 500
CHECKPOINT_SECONDS = 60  # how often watched time is written to config.json
PROGRESS_SYNC_SECONDS = 300  # how often Kick's own progress is read while watching
CLAIM_RETRY_SECONDS = 600
REWARD_FIRST_CHECK_SECONDS = 30  # first reward-case check after start
REWARD_MIN_INTERVAL_SECONDS = 5 * 60
REWARD_MAX_INTERVAL_SECONDS = 60 * 60
OFFLINE_RETRY_SECONDS = 120  # skip a drop with no live creator for this long
