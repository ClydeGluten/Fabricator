"""Resolve Minecraft item textures and localized names from vanilla & mod jars.

Sources (searched in order):
  1. Server's installed mod jars (``<server>/mods/*.jar``) for modded items,
     models, textures, and lang files (``en_us.json``, ``ru_ru.json``).
  2. Lazily cached vanilla Minecraft client assets downloaded once per game
     version from Mojang's official version manifest (server jars do not ship
     ``assets/``). Only the lightweight item/block textures, models, and lang
     files are kept on disk under ``<DATA_DIR>/.cache/mc-assets/<version>/``.

Block models inheriting from standard full cubes are rendered into crisp 32x32
isometric block icons via Pillow; animated vertical texture strips are cropped
to their first square frame.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Optional

import requests
from PIL import Image, ImageEnhance

logger = logging.getLogger(__name__)

_MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
_RESOURCES_BASE = "https://resources.download.minecraft.net"
_HTTP_TIMEOUT = 15
_JAR_DOWNLOAD_TIMEOUT = 90
_RETRY_COOLDOWN_SECONDS = 300

_SAFE_NS_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
_SAFE_ITEM_RE = re.compile(r"^[a-z0-9_./-]{1,128}$")
_SAFE_VER_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")

_CUBE_PARENTS = (
    "block/cube",
    "block/cube_all",
    "block/cube_column",
    "block/cube_column_horizontal",
    "block/cube_bottom_top",
    "block/cube_top",
    "block/orientable",
    "block/orientable_with_bottom",
    "block/orientable_vertical",
    "block/leaves",
    "block/grass_block",
    "block/template_glazed_terracotta",
    "block/cube_mirrored_all",
    "block/cube_directional",
)

# Grass & foliage textures are grayscale in vanilla jars and tinted at runtime.
_TINT_RULES: list[tuple[str, tuple[int, int, int]]] = [
    ("grass_block_top", (124, 189, 107)),
    ("short_grass", (124, 189, 107)),
    ("tall_grass", (124, 189, 107)),
    ("fern", (124, 189, 107)),
    ("lily_pad", (113, 193, 92)),
    ("vine", (102, 168, 76)),
    ("sugar_cane", (146, 212, 118)),
    ("oak_leaves", (98, 168, 69)),
    ("birch_leaves", (128, 167, 85)),
    ("spruce_leaves", (97, 153, 97)),
    ("jungle_leaves", (89, 174, 48)),
    ("acacia_leaves", (120, 168, 66)),
    ("dark_oak_leaves", (89, 153, 56)),
    ("mangrove_leaves", (114, 168, 72)),
    ("leaves", (98, 168, 69)),
]

_vanilla_locks_guard = threading.Lock()
_vanilla_locks: dict[str, threading.Lock] = {}
_vanilla_failed_at: dict[str, float] = {}

_mod_index_lock = threading.Lock()
_mod_index_cache: dict[str, tuple[str, "ModAssetIndex"]] = {}

_lang_cache_lock = threading.Lock()
_lang_cache: dict[tuple[str, str, str, str], dict[str, str]] = {}


def _cache_root() -> Path:
    from backend.core.config import get_config
    return Path(get_config().SERVERS_FILE).parent / ".cache"


def _safe_version_key(version: Optional[str]) -> str:
    v = (version or "").strip()
    if v and _SAFE_VER_RE.fullmatch(v) and ".." not in v:
        return v
    return "latest"


def validate_item_parts(namespace: str, item_name: str) -> tuple[str, str]:
    ns = (namespace or "").strip().lower()
    name = (item_name or "").strip().lower()
    if not _SAFE_NS_RE.fullmatch(ns) or ".." in ns:
        raise ValueError("Invalid item namespace.")
    if not _SAFE_ITEM_RE.fullmatch(name) or ".." in name or name.startswith("/") or name.endswith("/"):
        raise ValueError("Invalid item name.")
    return ns, name


def split_resource_id(raw: str, default_ns: str = "minecraft") -> tuple[str, str]:
    text = (raw or "").strip()
    if ":" in text:
        ns, path = text.split(":", 1)
        return ns.strip().lower(), path.strip().lower()
    return default_ns, text.lower()


# ---------------------------------------------------------------------------
# Vanilla asset cache (downloaded lazily from Mojang piston-meta)
# ---------------------------------------------------------------------------

def _get_version_lock(key: str) -> threading.Lock:
    with _vanilla_locks_guard:
        lock = _vanilla_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _vanilla_locks[key] = lock
        return lock


def _vanilla_dir(mc_version: Optional[str]) -> Path:
    return _cache_root() / "mc-assets" / _safe_version_key(mc_version)


_VANILLA_ZIP_NAME = "vanilla-assets-v3.zip"
_ICON_CACHE_SCHEMA = "v3"

_BANNER_COLORS: dict[str, tuple[int, int, int]] = {
    "white": (249, 255, 254),
    "orange": (249, 128, 29),
    "magenta": (199, 78, 189),
    "light_blue": (58, 179, 218),
    "yellow": (254, 216, 61),
    "lime": (128, 199, 31),
    "pink": (243, 139, 170),
    "gray": (71, 79, 82),
    "light_gray": (157, 157, 151),
    "cyan": (22, 156, 156),
    "purple": (137, 50, 184),
    "blue": (60, 68, 170),
    "brown": (131, 84, 50),
    "green": (94, 124, 22),
    "red": (176, 46, 38),
    "black": (29, 29, 33),
}

_ENTITY_TEXTURE_PREFIXES = (
    "textures/entity/shield_base",
    "textures/entity/shield/shield_base",
    "textures/entity/chest/",
    "textures/entity/shulker/",
    "textures/entity/banner_base",
    "textures/entity/banner/banner_base",
    "textures/entity/bed/",
    "textures/entity/conduit/",
    "textures/entity/decorated_pot/",
)


def _wanted_vanilla_entry(name: str) -> bool:
    if not name.startswith("assets/minecraft/"):
        return False
    sub = name[len("assets/minecraft/"):]
    if sub == "lang/en_us.json":
        return True
    if sub.startswith(("items/", "models/item/", "models/block/")) and sub.endswith(".json"):
        return True
    if sub.startswith(("textures/item/", "textures/block/")) and sub.endswith(".png"):
        return True
    if sub.endswith(".png") and sub.startswith(_ENTITY_TEXTURE_PREFIXES):
        return True
    return False


def _allow_remote_fetch() -> bool:
    return not bool(os.environ.get("PYTEST_CURRENT_TEST"))


def ensure_vanilla_assets(mc_version: Optional[str]) -> Optional[Path]:
    """Ensure compact ``vanilla-assets-v2.zip`` exists for ``mc_version``.

    Returns the path to ``vanilla-assets-v2.zip`` or ``None`` if unavailable
    (offline or download error). Safe for concurrent calls.
    """
    ver_key = _safe_version_key(mc_version)
    target_dir = _vanilla_dir(ver_key)
    zip_path = target_dir / _VANILLA_ZIP_NAME
    if zip_path.is_file():
        return zip_path

    if not _allow_remote_fetch():
        return _find_any_cached_vanilla_zip()

    # Avoid hammering Mojang if offline or version lookup recently failed.
    now = time.monotonic()
    last_fail = _vanilla_failed_at.get(ver_key)
    if last_fail is not None and (now - last_fail) < _RETRY_COOLDOWN_SECONDS:
        return _find_any_cached_vanilla_zip()

    lock = _get_version_lock(ver_key)
    with lock:
        if zip_path.is_file():
            return zip_path
        last_fail = _vanilla_failed_at.get(ver_key)
        if last_fail is not None and (time.monotonic() - last_fail) < _RETRY_COOLDOWN_SECONDS:
            return _find_any_cached_vanilla_zip()

        try:
            _download_vanilla_subset(ver_key, target_dir, zip_path)
            _vanilla_failed_at.pop(ver_key, None)
            return zip_path if zip_path.is_file() else None
        except Exception as exc:
            logger.warning("mc-assets: failed to cache vanilla assets for %s: %s", ver_key, type(exc).__name__)
            _vanilla_failed_at[ver_key] = time.monotonic()
            return _find_any_cached_vanilla_zip()


def _find_any_cached_vanilla_zip() -> Optional[Path]:
    root = _cache_root() / "mc-assets"
    if not root.is_dir():
        return None
    candidates = sorted(root.glob(f"*/{_VANILLA_ZIP_NAME}"), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _download_vanilla_subset(ver_key: str, target_dir: Path, zip_path: Path) -> None:
    manifest = requests.get(_MANIFEST_URL, timeout=_HTTP_TIMEOUT)
    manifest.raise_for_status()
    mdata = manifest.json()
    versions = mdata.get("versions") or []

    entry = next((v for v in versions if v.get("id") == ver_key), None)
    if entry is None:
        latest_rel = (mdata.get("latest") or {}).get("release")
        entry = next((v for v in versions if v.get("id") == latest_rel), None)
    if entry is None and versions:
        entry = versions[0]
    if not entry or not entry.get("url"):
        raise RuntimeError("No matching version in Mojang manifest")

    ver_meta = requests.get(entry["url"], timeout=_HTTP_TIMEOUT)
    ver_meta.raise_for_status()
    vdata = ver_meta.json()
    client_url = ((vdata.get("downloads") or {}).get("client") or {}).get("url")
    if not client_url:
        raise RuntimeError("No client download URL in version metadata")

    target_dir.mkdir(parents=True, exist_ok=True)
    tmp_jar_fd, tmp_jar_str = tempfile.mkstemp(prefix=".client-", suffix=".jar", dir=str(target_dir))
    tmp_jar = Path(tmp_jar_str)
    tmp_out_fd, tmp_out_str = tempfile.mkstemp(prefix=".vanilla-assets-", suffix=".zip", dir=str(target_dir))
    tmp_out = Path(tmp_out_str)
    os.close(tmp_out_fd)

    try:
        with requests.get(client_url, stream=True, timeout=_JAR_DOWNLOAD_TIMEOUT) as resp:
            resp.raise_for_status()
            with os.fdopen(tmp_jar_fd, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=131072):
                    if chunk:
                        fh.write(chunk)

        # Fetch official Russian translation JSON from Mojang asset index (best-effort)
        ru_bytes: Optional[bytes] = None
        try:
            ru_bytes = _fetch_vanilla_lang(vdata, "minecraft/lang/ru_ru.json")
        except Exception as exc:
            logger.debug("mc-assets: ru_ru.json fetch skipped: %s", type(exc).__name__)

        with zipfile.ZipFile(tmp_jar, "r") as zin, zipfile.ZipFile(
            tmp_out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zout:
            for info in zin.infolist():
                if _wanted_vanilla_entry(info.filename):
                    zout.writestr(info.filename, zin.read(info.filename))
            if ru_bytes:
                zout.writestr("assets/minecraft/lang/ru_ru.json", ru_bytes)

        os.replace(tmp_out, zip_path)
    finally:
        for p in (tmp_jar, tmp_out):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass


def _fetch_vanilla_lang(vdata: dict[str, Any], object_key: str) -> Optional[bytes]:
    idx_url = (vdata.get("assetIndex") or {}).get("url")
    if not idx_url:
        return None
    idx_resp = requests.get(idx_url, timeout=_HTTP_TIMEOUT)
    idx_resp.raise_for_status()
    objects = (idx_resp.json().get("objects") or {})
    obj = objects.get(object_key)
    if not obj or not obj.get("hash"):
        return None
    h = str(obj["hash"])
    if len(h) < 4:
        return None
    lang_resp = requests.get(f"{_RESOURCES_BASE}/{h[:2]}/{h}", timeout=_HTTP_TIMEOUT)
    lang_resp.raise_for_status()
    return lang_resp.content


# ---------------------------------------------------------------------------
# Mod jar asset index (per server install path, invalidated on mods/ change)
# ---------------------------------------------------------------------------

class ModAssetIndex:
    """In-memory index mapping ``assets/...`` entry paths to their source jar."""

    def __init__(self, signature: str, entries: dict[str, Path]) -> None:
        self.signature = signature
        self.entries = entries

    def read_bytes(self, asset_path: str) -> Optional[bytes]:
        jar = self.entries.get(asset_path)
        if jar is None:
            return None
        try:
            with zipfile.ZipFile(jar, "r") as zf:
                return zf.read(asset_path)
        except (OSError, KeyError, zipfile.BadZipFile):
            return None


def _mods_signature(mods_dir: Path) -> tuple[str, list[Path]]:
    if not mods_dir.is_dir():
        return "nomods", []
    jars = sorted(p for p in mods_dir.iterdir() if p.is_file() and p.suffix.lower() == ".jar")
    if not jars:
        return "empty", []
    h = hashlib.sha256()
    for jar in jars:
        try:
            st = jar.stat()
            h.update(f"{jar.name}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
        except OSError:
            continue
    return h.hexdigest()[:16], jars


def _get_mod_index(install_path: Path) -> ModAssetIndex:
    key = str(install_path.resolve())
    mods_dir = install_path / "mods"
    sig, jars = _mods_signature(mods_dir)

    with _mod_index_lock:
        cached = _mod_index_cache.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]

    entries: dict[str, Path] = {}
    for jar in jars:
        try:
            with zipfile.ZipFile(jar, "r") as zf:
                for name in zf.namelist():
                    if not name.startswith("assets/"):
                        continue
                    if (
                        name.endswith(".png")
                        and ("/textures/item/" in name or "/textures/block/" in name)
                    ) or (
                        name.endswith(".json")
                        and (
                            "/items/" in name
                            or "/models/item/" in name
                            or "/models/block/" in name
                            or name.endswith("/lang/en_us.json")
                            or name.endswith("/lang/ru_ru.json")
                        )
                    ):
                        entries.setdefault(name, jar)
        except (OSError, zipfile.BadZipFile):
            continue

    index = ModAssetIndex(sig, entries)
    with _mod_index_lock:
        _mod_index_cache[key] = (sig, index)
    return index


class _CombinedAssetReader:
    """Reads asset files from mod jars first, then vanilla-assets.zip."""

    def __init__(self, mod_index: ModAssetIndex, vanilla_zip: Optional[Path]) -> None:
        self.mod_index = mod_index
        self.vanilla_zip = vanilla_zip
        self._vanilla_zf: Optional[zipfile.ZipFile] = None
        self._vanilla_names: set[str] = set()

    def __enter__(self) -> "_CombinedAssetReader":
        if self.vanilla_zip and self.vanilla_zip.is_file():
            try:
                self._vanilla_zf = zipfile.ZipFile(self.vanilla_zip, "r")
                self._vanilla_names = set(self._vanilla_zf.namelist())
            except (OSError, zipfile.BadZipFile):
                self._vanilla_zf = None
        return self

    def __exit__(self, *_args) -> None:
        if self._vanilla_zf is not None:
            try:
                self._vanilla_zf.close()
            except OSError:
                pass
            self._vanilla_zf = None

    def read_bytes(self, asset_path: str) -> Optional[bytes]:
        data = self.mod_index.read_bytes(asset_path)
        if data is not None:
            return data
        if self._vanilla_zf is not None and asset_path in self._vanilla_names:
            try:
                return self._vanilla_zf.read(asset_path)
            except (OSError, KeyError):
                return None
        return None

    def read_json(self, asset_path: str) -> Optional[dict[str, Any]]:
        raw = self.read_bytes(asset_path)
        if raw is None:
            return None
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None


# ---------------------------------------------------------------------------
# Model chain resolution & PNG rendering
# ---------------------------------------------------------------------------

def _extract_model_from_item_def(node: Any) -> Optional[str]:
    """Extract a model reference from a 1.21.4+ ``assets/<ns>/items/*.json`` tree."""
    if not isinstance(node, dict):
        return None
    mtype = str(node.get("type") or "")
    if mtype in ("minecraft:model", "model") and isinstance(node.get("model"), str):
        return node["model"]
    if isinstance(node.get("model"), dict):
        found = _extract_model_from_item_def(node["model"])
        if found:
            return found
    if isinstance(node.get("model"), str) and not mtype:
        return node["model"]
    # Condition: prefer default/unpressed state (on_false)
    for key in ("on_false", "fallback", "on_true"):
        if key in node:
            found = _extract_model_from_item_def(node[key])
            if found:
                return found
    # Range dispatch (compass/clock/bow): pick middle entry or first entry
    entries = node.get("entries")
    if isinstance(entries, list) and entries:
        mid = entries[len(entries) // 2]
        if isinstance(mid, dict):
            found = _extract_model_from_item_def(mid.get("model"))
            if found:
                return found
    # Select / composite
    for key in ("cases", "models"):
        seq = node.get(key)
        if isinstance(seq, list):
            for entry in seq:
                candidate = entry.get("model") if isinstance(entry, dict) and "model" in entry else entry
                found = _extract_model_from_item_def(candidate)
                if found:
                    return found
    # Special models (e.g. chest, shield, bed, shulker) sometimes specify a base model
    if isinstance(node.get("base"), str):
        return node["base"]
    return None


def _resolve_model_chain(
    reader: _CombinedAssetReader,
    model_ref: str,
    default_ns: str,
) -> tuple[dict[str, str], list[str]]:
    """Walk parent chain and return ``(merged_textures, normalized_parents)``."""
    textures: dict[str, str] = {}
    parents: list[str] = []
    cur_ref = model_ref
    seen: set[str] = set()

    for _ in range(10):
        ns, path = split_resource_id(cur_ref, default_ns=default_ns)
        key = f"{ns}:{path}"
        if key in seen:
            break
        seen.add(key)
        parents.append(path)

        data = reader.read_json(f"assets/{ns}/models/{path}.json")
        if data is None:
            break
        raw_tex = data.get("textures")
        if isinstance(raw_tex, dict):
            for k, v in raw_tex.items():
                if isinstance(v, str) and k not in textures:
                    textures[k] = v
        parent = data.get("parent")
        if not isinstance(parent, str) or not parent.strip():
            break
        cur_ref = parent

    return textures, parents


def _deref_texture(textures: dict[str, str], key: str) -> Optional[str]:
    val = textures.get(key)
    for _ in range(6):
        if not isinstance(val, str):
            return None
        if not val.startswith("#"):
            return val
        val = textures.get(val[1:])
    return None


def _is_cube_model(parents: list[str]) -> bool:
    for p in parents:
        norm = p.lstrip("/")
        if norm in _CUBE_PARENTS or norm.startswith("block/cube"):
            return True
    return False


def _load_texture_image(
    reader: _CombinedAssetReader,
    tex_ref: str,
    default_ns: str = "minecraft",
    apply_tint: bool = True,
) -> Optional[Image.Image]:
    ns, path = split_resource_id(tex_ref, default_ns=default_ns)
    raw = reader.read_bytes(f"assets/{ns}/textures/{path}.png")
    if raw is None:
        return None
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
    except Exception:
        return None

    # Animated textures are vertical filmstrips (e.g. 16x512). Crop frame 0.
    w, h = img.size
    if w > 0 and h > w and (h % w == 0 or h >= w * 2):
        img = img.crop((0, 0, w, w))

    if apply_tint:
        leaf_name = path.rsplit("/", 1)[-1]
        for marker, rgb in _TINT_RULES:
            if leaf_name == marker or leaf_name.endswith("_" + marker):
                img = _multiply_tint(img, rgb)
                break

    return img


def _multiply_tint(img: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    tr, tg, tb = rgb
    px = img.load()
    out = img.copy()
    opx = out.load()
    w, h = img.size
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            opx[x, y] = ((r * tr) // 255, (g * tg) // 255, (b * tb) // 255, a)
    return out


def _render_isometric_cube(
    top: Image.Image,
    left: Image.Image,
    right: Image.Image,
    size: int = 32,
) -> Image.Image:
    """Render a crisp 2D isometric Minecraft block icon from 3 face textures."""
    # Draw on a 64x64 pixel canvas then downsample cleanly, or draw directly at 32x32.
    face_sz = 16
    top_f = top.resize((face_sz, face_sz), Image.Resampling.NEAREST)
    left_f = ImageEnhance.Brightness(left.resize((face_sz, face_sz), Image.Resampling.NEAREST)).enhance(0.80)
    right_f = ImageEnhance.Brightness(right.resize((face_sz, face_sz), Image.Resampling.NEAREST)).enhance(0.62)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = canvas.load()
    tpx = top_f.load()
    lpx = left_f.load()
    rpx = right_f.load()

    # Isometric projection geometry inside a 32x32 tile:
    #   top diamond center=(16, 8), half-width=14, half-height=7
    #   left face x in [2..16), y shifts down by +0.5*dx, height=15
    #   right face x in [16..30), y shifts up by -0.5*dx, height=15
    half_w = 14
    half_h = 7
    side_h = 15
    cx = size // 2
    top_y = 2

    # 1. Top diamond: iterate destination pixels inside bounding box
    for py in range(top_y, top_y + 2 * half_h + 1):
        for pxx in range(cx - half_w, cx + half_w):
            dx = (pxx - cx + 0.5) / half_w
            dy = (py - (top_y + half_h) + 0.5) / half_h
            u = (dx + dy + 1.0) * 0.5
            v = (dy - dx + 1.0) * 0.5
            if 0.0 <= u < 1.0 and 0.0 <= v < 1.0:
                color = tpx[int(u * face_sz), int(v * face_sz)]
                if color[3] > 0:
                    px[pxx, py] = color

    # 2. Left face: x from cx - half_w to cx - 1
    for i in range(half_w):
        pxx = cx - half_w + i
        u = i / half_w
        y_start = top_y + half_h + (i * half_h) // half_w
        for j in range(side_h):
            py = y_start + j
            if 0 <= py < size:
                color = lpx[int(u * face_sz), int((j / side_h) * face_sz)]
                if color[3] > 0:
                    px[pxx, py] = color

    # 3. Right face: x from cx to cx + half_w - 1
    for i in range(half_w):
        pxx = cx + i
        u = i / half_w
        y_start = top_y + 2 * half_h - ((i * half_h) // half_w)
        for j in range(side_h):
            py = y_start + j
            if 0 <= py < size:
                color = rpx[int(u * face_sz), int((j / side_h) * face_sz)]
                if color[3] > 0:
                    px[pxx, py] = color

    return canvas


def _load_raw_png(reader: _CombinedAssetReader, asset_path: str) -> Optional[Image.Image]:
    raw = reader.read_bytes(asset_path)
    if raw is None:
        return None
    try:
        return Image.open(io.BytesIO(raw)).convert("RGBA")
    except Exception:
        return None


def _render_special_vanilla_item(
    reader: _CombinedAssetReader,
    item_name: str,
) -> Optional[Image.Image]:
    """Render entity-baked vanilla items (shield, chests, shulker boxes, banners)."""
    # 1. Shield (64x64 entity sheet: front face is at (1, 1, 13, 23) = 12x22 px)
    if item_name == "shield":
        sheet = (
            _load_raw_png(reader, "assets/minecraft/textures/entity/shield/shield_base_nopattern.png")
            or _load_raw_png(reader, "assets/minecraft/textures/entity/shield_base_nopattern.png")
            or _load_raw_png(reader, "assets/minecraft/textures/entity/shield/shield_base.png")
            or _load_raw_png(reader, "assets/minecraft/textures/entity/shield_base.png")
        )
        if sheet is not None and sheet.width >= 14 and sheet.height >= 24:
            scale = max(1, sheet.width // 64)
            front = sheet.crop((1 * scale, 1 * scale, 13 * scale, 23 * scale))
            resized = front.resize((16, 29), Image.Resampling.NEAREST)
            canvas = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            canvas.paste(resized, (8, 2), resized)
            return canvas

    # 2. Chests (64x64 entity sheet, MC 1.15+ layout)
    chest_tex_map = {
        "chest": "assets/minecraft/textures/entity/chest/normal.png",
        "trapped_chest": "assets/minecraft/textures/entity/chest/trapped.png",
        "ender_chest": "assets/minecraft/textures/entity/chest/ender.png",
    }
    if item_name in chest_tex_map:
        sheet = _load_raw_png(reader, chest_tex_map[item_name])
        if sheet is not None and sheet.width >= 64 and sheet.height >= 64:
            s = max(1, sheet.width // 64)
            top = sheet.crop((14 * s, 0, 28 * s, 14 * s))
            front = Image.new("RGBA", (14 * s, 15 * s), (0, 0, 0, 0))
            front.paste(sheet.crop((14 * s, 14 * s, 28 * s, 19 * s)), (0, 0))
            front.paste(sheet.crop((14 * s, 33 * s, 28 * s, 43 * s)), (0, 5 * s))
            latch = sheet.crop((1 * s, 1 * s, 3 * s, 5 * s))
            front.paste(latch, (6 * s, 3 * s), latch)

            side = Image.new("RGBA", (14 * s, 15 * s), (0, 0, 0, 0))
            side.paste(sheet.crop((0, 14 * s, 14 * s, 19 * s)), (0, 0))
            side.paste(sheet.crop((0, 33 * s, 14 * s, 43 * s)), (0, 5 * s))
            return _render_isometric_cube(top, front, side, size=32)

    # 3. Shulker boxes (64x64 entity sheet)
    if item_name == "shulker_box" or item_name.endswith("_shulker_box"):
        color = item_name[: -len("_shulker_box")] if item_name.endswith("_shulker_box") else ""
        tex_name = f"shulker_{color}.png" if color else "shulker.png"
        sheet = _load_raw_png(reader, f"assets/minecraft/textures/entity/shulker/{tex_name}")
        if sheet is not None and sheet.width >= 64 and sheet.height >= 64:
            s = max(1, sheet.width // 64)
            top = sheet.crop((16 * s, 0, 32 * s, 16 * s))
            side = Image.new("RGBA", (16 * s, 16 * s), (0, 0, 0, 0))
            base_part = sheet.crop((0, 44 * s, 16 * s, 52 * s))
            lid_part = sheet.crop((0, 16 * s, 16 * s, 28 * s))
            side.paste(base_part, (0, 8 * s), base_part)
            side.paste(lid_part, (0, 0), lid_part)
            return _render_isometric_cube(top, side, side, size=32)

    # 4. Banners (64x64 banner_base.png tinted by color)
    if item_name.endswith("_banner"):
        color_key = item_name[: -len("_banner")]
        rgb = _BANNER_COLORS.get(color_key)
        sheet = (
            _load_raw_png(reader, "assets/minecraft/textures/entity/banner/banner_base.png")
            or _load_raw_png(reader, "assets/minecraft/textures/entity/banner_base.png")
        )
        if rgb and sheet is not None and sheet.width >= 64 and sheet.height >= 64:
            s = max(1, sheet.width // 64)
            cloth = _multiply_tint(sheet.crop((1 * s, 1 * s, 21 * s, 41 * s)), rgb)
            cloth_small = cloth.resize((12, 24), Image.Resampling.NEAREST)
            canvas = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            pole_color = (143, 119, 72, 255)
            for y in range(2, 30):
                canvas.putpixel((15, y), pole_color)
                canvas.putpixel((16, y), pole_color)
            for x in range(9, 23):
                canvas.putpixel((x, 2), pole_color)
                canvas.putpixel((x, 3), pole_color)
            canvas.paste(cloth_small, (10, 4), cloth_small)
            return canvas

    return None


def _compose_icon_image(
    reader: _CombinedAssetReader,
    ns: str,
    item_name: str,
) -> Optional[Image.Image]:
    # 0. Entity-rendered vanilla items whose item model only specifies a particle texture
    if ns == "minecraft":
        special = _render_special_vanilla_item(reader, item_name)
        if special is not None:
            return special

    # 1. Resolve model reference via MC 1.21.4+ items/<name>.json or classic models/item/<name>.json
    model_ref: Optional[str] = None
    item_def = reader.read_json(f"assets/{ns}/items/{item_name}.json")
    if item_def is not None:
        model_ref = _extract_model_from_item_def(item_def)
    if not model_ref:
        model_ref = f"{ns}:item/{item_name}"

    textures, parents = _resolve_model_chain(reader, model_ref, default_ns=ns)

    # 2. Flat 2D item (layer0 + optional layer1)
    layer0_ref = _deref_texture(textures, "layer0")
    if layer0_ref:
        base = _load_texture_image(reader, layer0_ref, default_ns=ns)
        if base is not None:
            layer1_ref = _deref_texture(textures, "layer1")
            if layer1_ref:
                ov = _load_texture_image(reader, layer1_ref, default_ns=ns)
                if ov is not None:
                    if ov.size != base.size:
                        ov = ov.resize(base.size, Image.Resampling.NEAREST)
                    base = Image.alpha_composite(base, ov)
            return base.resize((32, 32), Image.Resampling.NEAREST)

    # 3. Isometric 3D block if model inherits from cube*
    if textures and _is_cube_model(parents):
        all_ref = _deref_texture(textures, "all")
        top_ref = _deref_texture(textures, "top") or _deref_texture(textures, "up") or _deref_texture(textures, "end") or all_ref
        front_ref = _deref_texture(textures, "front") or _deref_texture(textures, "north") or _deref_texture(textures, "side") or all_ref
        side_ref = _deref_texture(textures, "side") or _deref_texture(textures, "west") or _deref_texture(textures, "east") or front_ref or all_ref

        if top_ref and side_ref and front_ref:
            top_img = _load_texture_image(reader, top_ref, default_ns=ns)
            left_img = _load_texture_image(reader, front_ref, default_ns=ns)
            right_img = _load_texture_image(reader, side_ref, default_ns=ns)
            if top_img and left_img and right_img:
                return _render_isometric_cube(top_img, left_img, right_img, size=32)

    # 4. Any texture declared in the model (torches, lanterns, chests, fences, custom mod models)
    if textures:
        preferred = ("texture", "all", "front", "side", "top", "end", "north", "wood", "wool", "plank", "particle")
        for key in (*preferred, *textures.keys()):
            ref = _deref_texture(textures, key)
            if ref:
                img = _load_texture_image(reader, ref, default_ns=ns)
                if img is not None:
                    return img.resize((32, 32), Image.Resampling.NEAREST)

    # 5. Direct texture fallbacks (special items like compass/clock, shields, chests, or simple mods)
    fallbacks = [
        f"{ns}:item/{item_name}",
        f"{ns}:item/{item_name}_00",
        f"{ns}:item/{item_name}_16",
        f"{ns}:block/{item_name}",
        f"{ns}:block/{item_name}_front",
        f"{ns}:block/{item_name}_side",
        f"{ns}:block/{item_name}_top",
    ]
    for fb in fallbacks:
        img = _load_texture_image(reader, fb, default_ns=ns)
        if img is not None:
            return img.resize((32, 32), Image.Resampling.NEAREST)

    return None


def get_item_icon_png(
    install_path: Path,
    mc_version: Optional[str],
    namespace: str,
    item_name: str,
) -> Optional[bytes]:
    """Return PNG bytes for ``namespace:item_name`` or ``None`` if unavailable."""
    ns, name = validate_item_parts(namespace, item_name)
    mod_index = _get_mod_index(install_path)
    ver_key = _safe_version_key(mc_version)

    # Disk icon cache keyed by schema + version + mods signature so icons load in <1ms
    icon_cache_dir = _cache_root() / "mc-icons" / f"{_ICON_CACHE_SCHEMA}-{ver_key}-{mod_index.signature}"
    safe_file = f"{ns}__{name.replace('/', '__')}.png"
    cached_png = icon_cache_dir / safe_file
    if cached_png.is_file():
        try:
            return cached_png.read_bytes()
        except OSError:
            pass

    vanilla_zip = ensure_vanilla_assets(mc_version)
    with _CombinedAssetReader(mod_index, vanilla_zip) as reader:
        img = _compose_icon_image(reader, ns, name)

    if img is None:
        return None

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    try:
        icon_cache_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_str = tempfile.mkstemp(prefix=".icon-", suffix=".png", dir=str(icon_cache_dir))
        tmp = Path(tmp_str)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(png_bytes)
            os.replace(tmp, cached_png)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
    except OSError:
        pass

    return png_bytes


# ---------------------------------------------------------------------------
# Localized item / enchantment / trim names from vanilla + mod lang files
# ---------------------------------------------------------------------------

def get_translations(
    install_path: Path,
    mc_version: Optional[str],
    lang: str = "en",
) -> dict[str, str]:
    """Return merged lang dict (vanilla + mods) for ``lang`` ('ru' or 'en')."""
    norm_lang = "ru" if (lang or "").lower().startswith("ru") else "en"
    mod_index = _get_mod_index(install_path)
    ver_key = _safe_version_key(mc_version)
    cache_key = (str(install_path.resolve()), ver_key, mod_index.signature, norm_lang)

    with _lang_cache_lock:
        cached = _lang_cache.get(cache_key)
        if cached is not None:
            return cached

    merged: dict[str, str] = {}
    vanilla_zip = ensure_vanilla_assets(mc_version)

    def _merge_json_bytes(raw: Optional[bytes]) -> None:
        if not raw:
            return
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(k, str) and isinstance(v, str):
                        merged[k] = v
        except ValueError:
            pass

    # 1. Vanilla en_us (base fallback)
    if vanilla_zip and vanilla_zip.is_file():
        try:
            with zipfile.ZipFile(vanilla_zip, "r") as zf:
                if "assets/minecraft/lang/en_us.json" in zf.namelist():
                    _merge_json_bytes(zf.read("assets/minecraft/lang/en_us.json"))
        except (OSError, zipfile.BadZipFile):
            pass

    # 2. Mod en_us
    for entry_path in sorted(mod_index.entries):
        if entry_path.endswith("/lang/en_us.json"):
            _merge_json_bytes(mod_index.read_bytes(entry_path))

    # 3. Overlay Russian if requested
    if norm_lang == "ru":
        if vanilla_zip and vanilla_zip.is_file():
            try:
                with zipfile.ZipFile(vanilla_zip, "r") as zf:
                    if "assets/minecraft/lang/ru_ru.json" in zf.namelist():
                        _merge_json_bytes(zf.read("assets/minecraft/lang/ru_ru.json"))
            except (OSError, zipfile.BadZipFile):
                pass
        for entry_path in sorted(mod_index.entries):
            if entry_path.endswith("/lang/ru_ru.json"):
                _merge_json_bytes(mod_index.read_bytes(entry_path))

    with _lang_cache_lock:
        # Keep memory bounded
        if len(_lang_cache) > 32:
            _lang_cache.clear()
        _lang_cache[cache_key] = merged
    return merged


def prettify_id(resource_id: str) -> str:
    _, path = split_resource_id(resource_id)
    return path.replace("_", " ").replace("/", " ").title()


def translate_item_name(item_id: str, translations: dict[str, str]) -> str:
    ns, path = split_resource_id(item_id)
    for prefix in ("item", "block"):
        key = f"{prefix}.{ns}.{path}"
        if key in translations:
            return translations[key]
    return prettify_id(item_id)


def translate_enchantment_name(ench_id: str, translations: dict[str, str]) -> str:
    ns, path = split_resource_id(ench_id)
    key = f"enchantment.{ns}.{path}"
    if key in translations:
        return translations[key]
    return prettify_id(ench_id)


def translate_trim_pattern(pattern_id: str, translations: dict[str, str]) -> str:
    ns, path = split_resource_id(pattern_id)
    key = f"trim_pattern.{ns}.{path}"
    if key in translations:
        return translations[key]
    return prettify_id(pattern_id)


def translate_trim_material(material_id: str, translations: dict[str, str]) -> str:
    ns, path = split_resource_id(material_id)
    key = f"trim_material.{ns}.{path}"
    if key in translations:
        return translations[key]
    return prettify_id(material_id)


def translate_potion_name(item_id: str, potion_id: str, translations: dict[str, str]) -> str:
    _, item_path = split_resource_id(item_id)
    _, pot_path = split_resource_id(potion_id)
    # Strip long_/strong_ prefixes for lookup if needed
    for candidate in (pot_path, pot_path.removeprefix("long_").removeprefix("strong_")):
        key = f"item.minecraft.{item_path}.effect.{candidate}"
        if key in translations:
            return translations[key]
        key2 = f"item.minecraft.potion.effect.{candidate}"
        if key2 in translations:
            return translations[key2]
    return prettify_id(potion_id)
