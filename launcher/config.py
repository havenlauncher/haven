"""config.py: every setting comes from the environment or a local, git-ignored .env file.

Nothing secret is ever hard-coded. Private keys are NOT configuration: they live in the local
wallet file (see wallets.py) or are typed at a hidden prompt (autosell), and never leave the machine.
"""
from __future__ import annotations

import os

# The one place the project name lives in code. Rename here (plus README title, LICENSE, pyproject).
PROJECT_NAME = "PROJECT_NAME"

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC_RPC = "https://api.mainnet-beta.solana.com"


def _load_dotenv(path: str) -> None:
    """Minimal .env reader (KEY=VALUE lines). Real environment variables always win."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


_load_dotenv(os.path.join(REPO, ".env"))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


RPC_URL = env("LAUNCHER_RPC_URL", PUBLIC_RPC)
WS_URL = env("LAUNCHER_WS_URL") or RPC_URL.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
RPC_MIN_INTERVAL = float(env("LAUNCHER_RPC_MIN_INTERVAL", "0.28"))
RPC_IS_PUBLIC = RPC_URL.rstrip("/") == PUBLIC_RPC

DATA_DIR = os.path.abspath(env("LAUNCHER_DATA_DIR", os.path.join(REPO, ".local")))
WALLETS_FILE = os.path.join(DATA_DIR, "wallets.json")
MINT_POOL_FILE = os.path.join(DATA_DIR, "mint_pool.json")
LAUNCH_LOG = os.path.join(DATA_DIR, "launches.jsonl")
AUTOSELL_LOG = os.path.join(DATA_DIR, "autosell.jsonl")
RADAR_LOG = os.path.join(DATA_DIR, "radar.jsonl")
TX_CACHE_DIR = os.path.join(DATA_DIR, "cache", "tx")

PORT = int(env("LAUNCHER_PORT", "8860"))
MAX_DEV_BUY = float(env("LAUNCHER_MAX_DEV_BUY", "2.0"))
MINT_SUFFIX = env("LAUNCHER_MINT_SUFFIX", "pump")
IPFS_GATEWAY = env("LAUNCHER_IPFS_GATEWAY", "https://ipfs.io/ipfs/")
FIRST_BUY_FEE_BPS = int(env("LAUNCHER_FIRST_BUY_FEE_BPS", "125"))
USER_AGENT = "pump-launcher/0.1 (local)"


def data_dir() -> str:
    os.makedirs(DATA_DIR, exist_ok=True)
    return DATA_DIR


def rpc_label() -> str:
    """Safe to print or return over HTTP: never includes the URL (it may embed a key)."""
    return "public" if RPC_IS_PUBLIC else "custom"
