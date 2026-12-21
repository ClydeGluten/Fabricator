"""Read player NBT and issue a small allowlist of validated in-game actions.

Player files are strictly read-only. Live reads use vanilla's `data get entity`
through the existing process console, with an explicitly labelled save-file
fallback. No companion mod or exposed RCON listener is needed.
"""
from __future__ import annotations

import gzip
import io
import json
import math
import re
import struct
import uuid
from typing import Any, Optional

import nbtlib

from backend.server.manager import ServerManager
from backend.server.players import assets, files, lastseen, live, service
from backend.utils.time import iso_z_now, iso_z_from_timestamp

MAX_NBT_BYTES = 8 * 1024 * 1024
NAME_RE = re.compile(r"[A-Za-z0-9_]{1,16}")
DIMENSION_RE = re.compile(r"[a-z0-9_.-]+:[a-z0-9_./-]+")
GAME_MODES = ("survival", "creative", "adventure", "spectator")

_CURSE_ENCHANTMENTS = frozenset({
    "minecraft:binding_curse",
    "minecraft:vanishing_curse",
    "binding_curse",
    "vanishing_curse",
})

_SINGLE_LEVEL_ENCHANTMENTS = frozenset({
    "minecraft:aqua_affinity",
    "minecraft:binding_curse",
    "minecraft:channeling",
    "minecraft:flame",
    "minecraft:infinity",
    "minecraft:mending",
    "minecraft:multishot",
    "minecraft:silk_touch",
    "minecraft:vanishing_curse",
})

_NATURAL_GLINT_ITEMS = frozenset({
    "minecraft:enchanted_golden_apple",
    "minecraft:enchanted_book",
    "minecraft:nether_star",
    "minecraft:experience_bottle",
    "minecraft:end_crystal",
    "minecraft:debug_stick",
})

_BASE_RARITY: dict[str, str] = {
    "minecraft:creeper_banner_pattern": "uncommon",
    "minecraft:skull_banner_pattern": "uncommon",
    "minecraft:experience_bottle": "uncommon",
    "minecraft:dragon_breath": "uncommon",
    "minecraft:elytra": "uncommon",
    "minecraft:creeper_head": "uncommon",
    "minecraft:dragon_head": "uncommon",
    "minecraft:piglin_head": "uncommon",
    "minecraft:player_head": "uncommon",
    "minecraft:skeleton_skull": "uncommon",
    "minecraft:wither_skeleton_skull": "uncommon",
    "minecraft:zombie_head": "uncommon",
    "minecraft:heart_of_the_sea": "uncommon",
    "minecraft:nether_star": "uncommon",
    "minecraft:totem_of_undying": "uncommon",
    "minecraft:enchanted_book": "uncommon",
    "minecraft:beacon": "rare",
    "minecraft:conduit": "rare",
    "minecraft:end_crystal": "rare",
    "minecraft:golden_apple": "rare",
    "minecraft:trident": "rare",
    "minecraft:sniffer_egg": "uncommon",
    "minecraft:dragon_egg": "epic",
    "minecraft:enchanted_golden_apple": "epic",
    "minecraft:heavy_core": "epic",
    "minecraft:mace": "epic",
    "minecraft:command_block": "epic",
    "minecraft:barrier": "epic",
    "minecraft:light": "epic",
    "minecraft:debug_stick": "epic",
}

_RARITY_ORDER = ("common", "uncommon", "rare", "epic")

# Standard vanilla max durability values (used when item has damage but no
# explicit minecraft:max_damage component override).
_VANILLA_MAX_DURABILITY: dict[str, int] = {
    "wooden_sword": 59, "wooden_pickaxe": 59, "wooden_axe": 59, "wooden_shovel": 59, "wooden_hoe": 59,
    "golden_sword": 32, "golden_pickaxe": 32, "golden_axe": 32, "golden_shovel": 32, "golden_hoe": 32,
    "stone_sword": 131, "stone_pickaxe": 131, "stone_axe": 131, "stone_shovel": 131, "stone_hoe": 131,
    "iron_sword": 250, "iron_pickaxe": 250, "iron_axe": 250, "iron_shovel": 250, "iron_hoe": 250,
    "diamond_sword": 1561, "diamond_pickaxe": 1561, "diamond_axe": 1561, "diamond_shovel": 1561, "diamond_hoe": 1561,
    "netherite_sword": 2031, "netherite_pickaxe": 2031, "netherite_axe": 2031, "netherite_shovel": 2031, "netherite_hoe": 2031,
    "leather_helmet": 55, "leather_chestplate": 80, "leather_leggings": 75, "leather_boots": 65,
    "golden_helmet": 77, "golden_chestplate": 112, "golden_leggings": 105, "golden_boots": 91,
    "chainmail_helmet": 165, "chainmail_chestplate": 240, "chainmail_leggings": 225, "chainmail_boots": 195,
    "iron_helmet": 165, "iron_chestplate": 240, "iron_leggings": 225, "iron_boots": 195,
    "turtle_helmet": 275,
    "diamond_helmet": 363, "diamond_chestplate": 528, "diamond_leggings": 495, "diamond_boots": 429,
    "netherite_helmet": 407, "netherite_chestplate": 592, "netherite_leggings": 555, "netherite_boots": 481,
    "wolf_armor": 64,
    "elytra": 432,
    "shield": 336,
    "bow": 384,
    "crossbow": 465,
    "trident": 250,
    "mace": 500,
    "fishing_rod": 64,
    "flint_and_steel": 64,
    "shears": 238,
    "brush": 64,
    "carrot_on_a_stick": 25,
    "warped_fungus_on_a_stick": 100,
}

_MC_SECTION_RE = re.compile(r"§[0-9a-fk-orA-FK-OR]")


def valid_name(value):
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise ValueError("Use a Java player name (1–16 letters, digits or underscores).")
    return value


def _get(data, *keys, default=None):
    for key in keys:
        if key in data:
            return data[key]
    return default


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _to_roman(level: int) -> str:
    if level <= 0 or level > 255:
        return str(level)
    if level > 10:
        return str(level)
    return ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")[level]


def _extract_text_component(raw: Any) -> str:
    """Flatten a Minecraft text component (JSON string, NBT compound/list, or plain string)."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith(("{", "[", '"')):
            try:
                parsed = json.loads(text)
                return _extract_text_component(parsed)
            except ValueError:
                pass
        return _MC_SECTION_RE.sub("", text)
    if isinstance(raw, dict):
        parts = []
        if "text" in raw:
            parts.append(_extract_text_component(raw["text"]))
        elif "translate" in raw:
            parts.append(str(raw["translate"]))
        extra = raw.get("extra")
        if isinstance(extra, (list, nbtlib.List)):
            for child in extra:
                parts.append(_extract_text_component(child))
        return "".join(parts).strip()
    if isinstance(raw, (list, nbtlib.List)):
        return "".join(_extract_text_component(child) for child in raw).strip()
    return _MC_SECTION_RE.sub("", str(raw)).strip()


def _parse_enchantments(raw_item: dict, translations: dict[str, str]) -> list[dict[str, Any]]:
    comps = raw_item.get("components")
    tag = raw_item.get("tag")
    collected: list[tuple[str, int]] = []

    def _collect_component_map(value: Any) -> None:
        if not isinstance(value, dict):
            return
        # MC 1.20.5–1.21.4 uses {"levels": {"minecraft:sharpness": 5}};
        # MC 1.21.5+ / 26.x uses flat {"minecraft:sharpness": 5}.
        levels = value.get("levels") if isinstance(value.get("levels"), dict) else value
        for k, v in levels.items():
            if str(k) == "show_in_tooltip":
                continue
            lvl = _number(v)
            if lvl is not None and int(lvl) > 0:
                collected.append((str(k), int(lvl)))

    if isinstance(comps, dict):
        for comp_key in ("minecraft:enchantments", "enchantments", "minecraft:stored_enchantments", "stored_enchantments"):
            if comp_key in comps:
                _collect_component_map(comps[comp_key])

    if isinstance(tag, dict):
        for list_key in ("Enchantments", "StoredEnchantments", "ench"):
            entries = tag.get(list_key)
            if isinstance(entries, (list, nbtlib.List)):
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("id"):
                        lvl = _number(_get(entry, "lvl", "level", default=1))
                        if lvl is not None and int(lvl) > 0:
                            collected.append((str(entry["id"]), int(lvl)))

    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for ench_id, level in collected:
        norm_id = ench_id if ":" in ench_id else f"minecraft:{ench_id}"
        if norm_id in seen:
            continue
        seen.add(norm_id)
        name = assets.translate_enchantment_name(norm_id, translations)
        show_level = not (level == 1 and norm_id in _SINGLE_LEVEL_ENCHANTMENTS)
        result.append({
            "id": norm_id,
            "name": name,
            "level": level,
            "roman": _to_roman(level) if show_level else "",
            "cursed": norm_id in _CURSE_ENCHANTMENTS,
        })
    return result


def _parse_lore(raw_item: dict) -> list[str]:
    comps = raw_item.get("components")
    tag = raw_item.get("tag")
    raw_lore = None
    if isinstance(comps, dict):
        raw_lore = _get(comps, "minecraft:lore", "lore")
    if raw_lore is None and isinstance(tag, dict):
        disp = tag.get("display")
        if isinstance(disp, dict):
            raw_lore = disp.get("Lore")
    if not isinstance(raw_lore, (list, nbtlib.List)):
        return []
    lines = []
    for entry in list(raw_lore)[:16]:
        line = _extract_text_component(entry)
        if line:
            lines.append(line)
    return lines


def _parse_trim(raw_item: dict, translations: dict[str, str]) -> Optional[dict[str, str]]:
    comps = raw_item.get("components")
    tag = raw_item.get("tag")
    trim = None
    if isinstance(comps, dict):
        trim = _get(comps, "minecraft:trim", "trim")
    if trim is None and isinstance(tag, dict):
        trim = tag.get("Trim")
    if not isinstance(trim, dict):
        return None
    pattern = str(trim.get("pattern") or "").strip()
    material = str(trim.get("material") or "").strip()
    if not pattern and not material:
        return None
    return {
        "pattern": pattern,
        "material": material,
        "patternName": assets.translate_trim_pattern(pattern, translations) if pattern else "",
        "materialName": assets.translate_trim_material(material, translations) if material else "",
    }


def _parse_potion(raw_item: dict, item_id: str, translations: dict[str, str]) -> Optional[str]:
    comps = raw_item.get("components")
    tag = raw_item.get("tag")
    potion_id = None
    if isinstance(comps, dict):
        pc = _get(comps, "minecraft:potion_contents", "potion_contents")
        if isinstance(pc, dict) and pc.get("potion"):
            potion_id = str(pc["potion"])
        elif isinstance(pc, str):
            potion_id = pc
    if not potion_id and isinstance(tag, dict) and tag.get("Potion"):
        potion_id = str(tag["Potion"])
    if not potion_id:
        return None
    return assets.translate_potion_name(item_id, potion_id, translations)


def _parse_contents(raw_item: dict, translations: dict[str, str]) -> list[dict[str, Any]]:
    comps = raw_item.get("components")
    tag = raw_item.get("tag")
    raw_list = None
    if isinstance(comps, dict):
        raw_list = _get(comps, "minecraft:bundle_contents", "bundle_contents")
        if raw_list is None:
            container = _get(comps, "minecraft:container", "container")
            if isinstance(container, (list, nbtlib.List)):
                raw_list = [e.get("item") for e in container if isinstance(e, dict) and isinstance(e.get("item"), dict)]
    if raw_list is None and isinstance(tag, dict):
        bet = tag.get("BlockEntityTag")
        if isinstance(bet, dict):
            raw_list = bet.get("Items")
    if not isinstance(raw_list, (list, nbtlib.List)):
        return []
    preview: list[dict[str, Any]] = []
    for entry in list(raw_list)[:12]:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        cid = str(entry["id"])
        cnt = _number(_get(entry, "count", "Count", default=1))
        if cnt is None or cnt <= 0:
            continue
        preview.append({
            "id": cid,
            "displayName": assets.translate_item_name(cid, translations),
            "count": int(cnt),
        })
    return preview


def _parse_rarity(raw_item: dict, item_id: str, enchanted: bool) -> str:
    comps = raw_item.get("components")
    explicit = None
    if isinstance(comps, dict):
        r = _get(comps, "minecraft:rarity", "rarity")
        if isinstance(r, str) and r.lower() in _RARITY_ORDER:
            explicit = r.lower()
    base = explicit or _BASE_RARITY.get(item_id, "common")
    if enchanted and not explicit:
        idx = _RARITY_ORDER.index(base)
        base = _RARITY_ORDER[min(idx + 1, len(_RARITY_ORDER) - 1)]
    return base


def _item(raw, slot=None, translations: Optional[dict[str, str]] = None):
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    count = _number(_get(raw, "count", "Count", default=1))
    if count is None or count <= 0:
        return None

    lang_map = translations or {}
    item_id = str(raw["id"])
    ns, item_path = assets.split_resource_id(item_id)
    comps = raw.get("components") if isinstance(raw.get("components"), dict) else {}
    tag = raw.get("tag") if isinstance(raw.get("tag"), dict) else {}

    # Custom name & display name
    raw_custom = _get(comps, "minecraft:custom_name", "custom_name")
    if raw_custom is None:
        disp = tag.get("display")
        if isinstance(disp, dict):
            raw_custom = disp.get("Name")
    custom_name = _extract_text_component(raw_custom) if raw_custom is not None else ""

    raw_item_name = _get(comps, "minecraft:item_name", "item_name")
    item_name_override = _extract_text_component(raw_item_name) if raw_item_name is not None else ""

    potion_name = _parse_potion(raw, item_id, lang_map)
    if item_name_override:
        display_name = item_name_override
    elif potion_name and item_path in ("potion", "splash_potion", "lingering_potion", "tipped_arrow"):
        display_name = potion_name
    else:
        display_name = assets.translate_item_name(item_id, lang_map)

    enchantments = _parse_enchantments(raw, lang_map)
    glint_override = _get(comps, "minecraft:enchantment_glint_override", "enchantment_glint_override")
    if isinstance(glint_override, (bool, int, nbtlib.Byte)):
        enchanted = bool(glint_override)
    else:
        enchanted = bool(enchantments) or (item_id in _NATURAL_GLINT_ITEMS)

    # Damage / Durability
    raw_damage = _get(comps, "minecraft:damage", "damage")
    if raw_damage is None:
        raw_damage = tag.get("Damage")
    damage_num = _number(raw_damage)
    damage = int(damage_num) if damage_num is not None and damage_num > 0 else 0

    raw_max_damage = _get(comps, "minecraft:max_damage", "max_damage")
    max_damage_num = _number(raw_max_damage)
    if max_damage_num is not None and max_damage_num > 0:
        max_damage = int(max_damage_num)
    elif ns == "minecraft" and item_path in _VANILLA_MAX_DURABILITY:
        max_damage = _VANILLA_MAX_DURABILITY[item_path]
    else:
        max_damage = None

    unbreakable = bool(
        ("minecraft:unbreakable" in comps)
        or ("unbreakable" in comps)
        or tag.get("Unbreakable")
    )

    raw_repair = _get(comps, "minecraft:repair_cost", "repair_cost")
    if raw_repair is None:
        raw_repair = tag.get("RepairCost")
    repair_num = _number(raw_repair)
    repair_cost = int(repair_num) if repair_num is not None and repair_num > 0 else 0

    entry: dict[str, Any] = {
        "slot": slot if slot is not None else int(_get(raw, "slot", "Slot", default=0)),
        "id": item_id,
        "namespace": ns,
        "itemName": item_path,
        "count": int(count),
        "displayName": display_name,
        "customName": custom_name or None,
        "enchantments": enchantments,
        "enchanted": enchanted,
        "rarity": _parse_rarity(raw, item_id, enchanted),
        "damage": damage,
        "maxDamage": max_damage,
        "unbreakable": unbreakable,
        "lore": _parse_lore(raw),
        "trim": _parse_trim(raw, lang_map),
        "potion": potion_name,
        "contents": _parse_contents(raw, lang_map),
        "repairCost": repair_cost,
        # SNBT preserves enchantments, custom names, modded components and item
        # data without guessing a particular component schema or rendering HTML.
        "data": raw.snbt()[:16384] if hasattr(raw, "snbt") else str(raw)[:16384],
    }
    return entry


def _items(raw, translations: Optional[dict[str, str]] = None):
    if not isinstance(raw, (list, nbtlib.List)):
        return []
    return [item for entry in raw[:256] if (item := _item(entry, translations=translations)) is not None]


def normalize(data, translations: Optional[dict[str, str]] = None):
    """Project only the player-card fields, supporting old and new NBT names."""
    position = _get(data, "Pos", "pos", default=[])
    coordinates = None
    if isinstance(position, (list, nbtlib.List)) and len(position) == 3:
        values = [_number(v) for v in position]
        if all(v is not None for v in values):
            coordinates = dict(zip(("x", "y", "z"), values))
    mode = _get(data, "playerGameType", "game_mode", "player_game_type")
    if isinstance(mode, str):
        game_mode = str(mode)
    else:
        game_mode = GAME_MODES[int(mode)] if _number(mode) in range(4) else None
    inventory = _items(_get(data, "Inventory", "inventory", default=[]), translations=translations)
    equipment = []
    equipment_data = data.get("equipment", {})
    if isinstance(equipment_data, dict):
        for slot, entry in equipment_data.items():
            item = _item(entry, str(slot), translations=translations)
            if item:
                equipment.append(item)
    # Classic saves keep worn armour and offhand in Inventory too.
    for item in inventory:
        if item["slot"] in (100, 101, 102, 103, -106, 150):
            labels = {100: "feet", 101: "legs", 102: "chest", 103: "head", -106: "offhand", 150: "offhand"}
            equipment.append({**item, "slot": labels[item["slot"]]})
    food = data.get("food", {})
    if not isinstance(food, dict):
        food = {}
    dimension = _get(data, "Dimension", "dimension")
    if isinstance(dimension, (int, nbtlib.Int)):
        dimension = {-1: "minecraft:the_nether", 0: "minecraft:overworld", 1: "minecraft:the_end"}.get(int(dimension), str(dimension))
    return {
        "position": coordinates,
        "dimension": str(dimension) if dimension is not None else None,
        "health": _number(_get(data, "Health", "health")),
        "food": _number(_get(data, "foodLevel", "food_level", default=food.get("food_level"))),
        "saturation": _number(_get(data, "foodSaturationLevel", "food_saturation_level", default=food.get("saturation_level"))),
        "experienceLevel": _number(_get(data, "XpLevel", "xp_level")),
        "gameMode": game_mode,
        "inventory": [item for item in inventory if 0 <= item["slot"] <= 35],
        "equipment": equipment,
        "enderChest": _items(_get(data, "EnderItems", "ender_items", "ender_chest", default=[]), translations=translations),
    }


def _known_uuid(install, server, name, online_player):
    if online_player and online_player.get("uuid"):
        return str(uuid.UUID(online_player["uuid"]))
    for filename in (service.USERCACHE_FILE, service.WHITELIST_FILE, service.OPS_FILE):
        entry = files.find_entry_by_name(files.read_json_list(install, filename), name)
        if entry and entry.get("uuid"):
            try:
                return str(uuid.UUID(entry["uuid"]))
            except (ValueError, TypeError, AttributeError):
                continue
    if not server.get("onlineMode", True):
        return str(files.offline_uuid(name))
    return None


def _saved_data(install, server, uid, translations: Optional[dict[str, str]] = None):
    if not uid:
        return None
    world = files._resolve_within(install, lastseen.read_level_name(install, server))
    candidates = []
    for layout in ("players/data", "playerdata"):
        for suffix in (".dat", ".dat_old"):
            path = files._resolve_within(install, str(world.relative_to(install.resolve()) / layout / (uid + suffix)))
            if path.is_file():
                candidates.append(path)
    if not candidates:
        return None
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            # Bounded decompression, never nbtlib.load directly on arbitrary
            # uploaded gzip data. The output timestamp is the save, not now.
            with gzip.open(path, "rb") as stream:
                raw = stream.read(MAX_NBT_BYTES + 1)
            if len(raw) > MAX_NBT_BYTES:
                continue
            parsed = nbtlib.File.parse(io.BytesIO(raw))
            return normalize(parsed, translations=translations), iso_z_from_timestamp(path.stat().st_mtime)
        except (OSError, EOFError, ValueError, TypeError, KeyError, IndexError, RecursionError, struct.error):
            continue
    raise ValueError("The saved player data is unreadable or too large.")


def get_details(registry, server, name, lang: str = "en"):
    valid_name(name)
    install = registry.resolve_install_path(server).resolve()
    online = live.list_online(registry, server)
    player = next((p for p in online if p["name"].lower() == name.lower()), None)
    if player:
        name = valid_name(player["name"])
    uid = _known_uuid(install, server, name, player)
    result = {"name": name, "uuid": uid, "online": bool(player), "available": False,
              "source": None, "capturedAt": None, "warning": None}

    mc_version = server.get("version") or server.get("minecraftVersion")
    translations = assets.get_translations(install, mc_version, lang=lang)

    if player:
        manager = registry.get_manager(str(server["id"]))
        pattern = re.compile(ServerManager._LOG_PREFIX + ServerManager._SYSTEM_CHAT
                             + re.escape(name) + r" has the following entity data: (\{.*\})$")
        try:
            reply = manager.query_command(f"data get entity {name}", pattern)
            if reply and len(reply.group(1)) <= MAX_NBT_BYTES:
                data = nbtlib.parse_nbt(reply.group(1))
                return {**result, **normalize(data, translations=translations), "available": True,
                        "source": "live", "capturedAt": iso_z_now()}
        except (RuntimeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            pass
        result["warning"] = "The live query did not return readable data. Showing the last save if available."
    saved = _saved_data(install, server, uid, translations=translations)
    if saved:
        data, saved_at = saved
        return {**result, **data, "available": True, "source": "saved", "capturedAt": saved_at}
    return result


def action_command(name, payload):
    """Validate before touching the console. Never accept raw commands/NBT."""
    valid_name(name)
    if not isinstance(payload, dict):
        raise ValueError("Expected an action object.")
    action = payload.get("action")
    if action == "heal":
        return f"effect give {name} minecraft:instant_health 1 10 true"
    if action == "feed":
        return f"effect give {name} minecraft:saturation 1 10 true"
    if action == "clear_effects":
        return f"effect clear {name}"
    if action == "gamemode":
        mode = payload.get("mode")
        if mode not in GAME_MODES:
            raise ValueError("Choose survival, creative, adventure or spectator.")
        return f"gamemode {mode} {name}"
    if action == "teleport_player":
        target = valid_name(payload.get("target"))
        return f"tp {name} {target}"
    if action == "teleport":
        dimension = payload.get("dimension")
        if not isinstance(dimension, str) or len(dimension) > 256 or not DIMENSION_RE.fullmatch(dimension):
            raise ValueError("Use a dimension ID, such as minecraft:overworld.")
        coords = []
        for axis in ("x", "y", "z"):
            raw = payload.get(axis)
            value = _number(raw)
            if isinstance(raw, bool) or value is None or abs(value) > 29_999_984:
                raise ValueError("Coordinates must be finite numbers within ±29,999,984.")
            # Vanilla centres integer X/Z coordinates on the block (+0.5).
            # Keep a decimal point so the coordinates entered in the card are
            # used exactly, including zero and negative integers.
            coordinate = format(value, ".8f").rstrip("0")
            coords.append(coordinate + "0" if coordinate.endswith(".") else coordinate)
        return f"execute in {dimension} run tp {name} {' '.join(coords)}"
    raise ValueError("Unknown player action.")


def perform_action(registry, server, name, payload):
    command = action_command(name, payload)
    if registry.get_status(str(server["id"])).get("status") != "running":
        raise service.ServerStateError("Start the server before using player actions.")
    names = {p["name"].lower() for p in live.list_online(registry, server)}
    if name.lower() not in names:
        raise service.ServerStateError("This player is offline. Saved player data is read-only.")
    if payload["action"] == "teleport_player" and payload["target"].lower() not in names:
        raise service.ServerStateError("The destination player is offline.")
    service._send(registry, str(server["id"]), command)
    # A successful stdin write is not a confirmed game effect. The UI says
    # 'command sent' and offers Refresh, rather than falsely claiming success.
    return {"sent": True, "action": payload["action"], "name": name}
