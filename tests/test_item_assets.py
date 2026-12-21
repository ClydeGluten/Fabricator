"""Tests for Minecraft item texture extraction, translations, and rich NBT metadata."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import nbtlib
from PIL import Image

from backend.server.players import assets, details


def _png_bytes(width: int = 16, height: int = 16, color=(80, 200, 220, 255)) -> bytes:
    img = Image.new("RGBA", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_mod_jar(jar_path: Path) -> None:
    jar_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(jar_path, "w") as zf:
        # 1.21.4+ item definition -> model -> 2D texture
        zf.writestr(
            "assets/mymod/items/ruby_sword.json",
            json.dumps({"model": {"type": "minecraft:model", "model": "mymod:item/ruby_sword"}}),
        )
        zf.writestr(
            "assets/mymod/models/item/ruby_sword.json",
            json.dumps({"parent": "item/handheld", "textures": {"layer0": "mymod:item/ruby_sword"}}),
        )
        zf.writestr("assets/mymod/textures/item/ruby_sword.png", _png_bytes(16, 16, (220, 40, 60, 255)))

        # Isometric 3D block item
        zf.writestr(
            "assets/mymod/models/item/ruby_block.json",
            json.dumps({"parent": "mymod:block/ruby_block"}),
        )
        zf.writestr(
            "assets/mymod/models/block/ruby_block.json",
            json.dumps({"parent": "block/cube_all", "textures": {"all": "mymod:block/ruby_block"}}),
        )
        zf.writestr("assets/mymod/textures/block/ruby_block.png", _png_bytes(16, 16, (180, 20, 40, 255)))

        # Animated vertical texture strip (16x64 -> 4 frames)
        zf.writestr(
            "assets/mymod/textures/item/magic_orb.png",
            _png_bytes(16, 64, (120, 80, 240, 255)),
        )

        # Lang files (EN + RU)
        zf.writestr(
            "assets/mymod/lang/en_us.json",
            json.dumps({
                "item.mymod.ruby_sword": "Ruby Sword",
                "enchantment.mymod.vampirism": "Vampirism",
            }),
        )
        zf.writestr(
            "assets/mymod/lang/ru_ru.json",
            json.dumps({
                "item.mymod.ruby_sword": "Рубиновый меч",
                "enchantment.mymod.vampirism": "Вампиризм",
            }),
        )


def test_mod_jar_icon_extraction_2d_block_and_animated(tmp_servers_root):
    install = Path(tmp_servers_root) / "servers" / "srv_assets"
    _make_mod_jar(install / "mods" / "mymod-1.0.jar")

    # 2D item
    sword_png = assets.get_item_icon_png(install, "26.3", "mymod", "ruby_sword")
    assert sword_png is not None
    img = Image.open(io.BytesIO(sword_png))
    assert img.size == (32, 32)

    # 3D isometric cube block
    block_png = assets.get_item_icon_png(install, "26.3", "mymod", "ruby_block")
    assert block_png is not None
    bimg = Image.open(io.BytesIO(block_png))
    assert bimg.size == (32, 32)
    # Isometric cube has transparent corners
    assert bimg.getpixel((0, 0))[3] == 0

    # Animated strip cropped to square frame
    orb_png = assets.get_item_icon_png(install, "26.3", "mymod", "magic_orb")
    assert orb_png is not None
    oimg = Image.open(io.BytesIO(orb_png))
    assert oimg.size == (32, 32)

    # Missing item returns None
    assert assets.get_item_icon_png(install, "26.3", "mymod", "nonexistent") is None


def test_vanilla_shield_uses_entity_texture_not_planks(tmp_servers_root):
    root = Path(tmp_servers_root)
    install = root / "servers" / "srv_shield"
    install.mkdir(parents=True, exist_ok=True)
    vanilla_dir = root / ".cache" / "mc-assets" / "26.3"
    vanilla_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(vanilla_dir / assets._VANILLA_ZIP_NAME, "w") as zf:
        zf.writestr(
            "assets/minecraft/models/item/shield.json",
            json.dumps({"textures": {"particle": "block/dark_oak_planks"}}),
        )
        zf.writestr("assets/minecraft/textures/block/dark_oak_planks.png", _png_bytes(16, 16, (90, 50, 20, 255)))
        # Shield entity sheet: iron rim at (1..12, 1..22) distinct from planks
        sheet = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        for y in range(1, 23):
            for x in range(1, 13):
                is_rim = x in (1, 12) or y in (1, 22)
                sheet.putpixel((x, y), (180, 180, 190, 255) if is_rim else (120, 80, 40, 255))
        buf = io.BytesIO()
        sheet.save(buf, format="PNG")
        zf.writestr("assets/minecraft/textures/entity/shield_base_nopattern.png", buf.getvalue())

    png = assets.get_item_icon_png(install, "26.3", "minecraft", "shield")
    assert png is not None
    img = Image.open(io.BytesIO(png))
    assert img.size == (32, 32)
    # Shield is tall & centered: left/right margins are transparent, rim is metallic gray
    assert img.getpixel((0, 16))[3] == 0
    assert img.getpixel((8, 2))[:3] == (180, 180, 190)


def test_mod_translations_ru_and_en(tmp_servers_root):
    install = Path(tmp_servers_root) / "servers" / "srv_lang"
    _make_mod_jar(install / "mods" / "mymod-1.0.jar")

    en_map = assets.get_translations(install, "26.3", lang="en")
    ru_map = assets.get_translations(install, "26.3", lang="ru")
    assert assets.translate_item_name("mymod:ruby_sword", en_map) == "Ruby Sword"
    assert assets.translate_item_name("mymod:ruby_sword", ru_map) == "Рубиновый меч"
    assert assets.translate_enchantment_name("mymod:vampirism", ru_map) == "Вампиризм"


def test_rich_nbt_enchantments_durability_trim_and_contents():
    snbt = '''{
        Inventory: [
            {
                Slot: 0b,
                id: "minecraft:diamond_sword",
                count: 1,
                components: {
                    "minecraft:custom_name": "Excalibur",
                    "minecraft:enchantments": {"minecraft:smite": 4, "minecraft:unbreaking": 3, "minecraft:vanishing_curse": 1},
                    "minecraft:damage": 211,
                    "minecraft:lore": ["Forged in fire"]
                }
            },
            {
                Slot: 1b,
                id: "minecraft:bundle",
                count: 1,
                components: {
                    "minecraft:bundle_contents": [{id: "minecraft:diamond", count: 5}]
                }
            }
        ],
        equipment: {
            chest: {
                id: "minecraft:diamond_chestplate",
                count: 1,
                components: {
                    "minecraft:trim": {material: "minecraft:emerald", pattern: "minecraft:coast"},
                    "minecraft:damage": 28
                }
            }
        }
    }'''
    translations = {
        "item.minecraft.diamond_sword": "Алмазный меч",
        "item.minecraft.diamond": "Алмаз",
        "enchantment.minecraft.smite": "Небесная кара",
        "enchantment.minecraft.unbreaking": "Прочность",
        "enchantment.minecraft.vanishing_curse": "Проклятие утраты",
        "trim_pattern.minecraft.coast": "Береговая отделка",
        "trim_material.minecraft.emerald": "Изумруд",
    }
    normalized = details.normalize(nbtlib.parse_nbt(snbt), translations=translations)

    sword = normalized["inventory"][0]
    assert sword["displayName"] == "Алмазный меч"
    assert sword["customName"] == "Excalibur"
    assert sword["enchanted"] is True
    assert sword["rarity"] == "uncommon"  # promoted from common because enchanted
    assert sword["damage"] == 211
    assert sword["maxDamage"] == 1561
    assert sword["lore"] == ["Forged in fire"]
    by_ench = {e["id"]: e for e in sword["enchantments"]}
    assert by_ench["minecraft:smite"]["name"] == "Небесная кара"
    assert by_ench["minecraft:smite"]["roman"] == "IV"
    assert by_ench["minecraft:vanishing_curse"]["cursed"] is True
    assert by_ench["minecraft:vanishing_curse"]["roman"] == ""

    bundle = normalized["inventory"][1]
    assert bundle["contents"] == [{"id": "minecraft:diamond", "displayName": "Алмаз", "count": 5}]

    chest = normalized["equipment"][0]
    assert chest["trim"]["patternName"] == "Береговая отделка"
    assert chest["trim"]["materialName"] == "Изумруд"
    assert chest["maxDamage"] == 528


def test_classic_pre_1_20_5_enchantments_parsed():
    snbt = '''{
        Inventory: [{
            Slot: 0b,
            id: "minecraft:iron_pickaxe",
            Count: 1b,
            tag: {
                Damage: 50,
                Unbreakable: 1b,
                Enchantments: [{id: "minecraft:efficiency", lvl: 5s}]
            }
        }]
    }'''
    normalized = details.normalize(nbtlib.parse_nbt(snbt))
    pick = normalized["inventory"][0]
    assert pick["damage"] == 50
    assert pick["maxDamage"] == 250
    assert pick["unbreakable"] is True
    assert pick["enchantments"][0]["level"] == 5
    assert pick["enchantments"][0]["roman"] == "V"


def test_item_icon_route_serves_png_and_validates(client, tmp_servers_root, monkeypatch):
    root = Path(tmp_servers_root)
    install = root / "servers" / "srv_icon"
    _make_mod_jar(install / "mods" / "mymod-1.0.jar")
    server = {"id": "srv_icon", "name": "Icon", "installPath": "srv_icon", "loader": "fabric", "version": "26.3"}
    (root / "servers.json").write_text(json.dumps([server]))

    registry = MagicMock()
    registry.resolve_install_path.return_value = install
    monkeypatch.setattr("backend.server.players.routes._registry", lambda: registry)

    ok = client.get("/api/servers/srv_icon/items/icon/mymod/ruby_sword")
    assert ok.status_code == 200
    assert ok.mimetype == "image/png"
    assert ok.data.startswith(b"\x89PNG")

    missing = client.get("/api/servers/srv_icon/items/icon/mymod/missing_item")
    assert missing.status_code == 404

    bad = client.get("/api/servers/srv_icon/items/icon/bad!ns/ruby_sword")
    assert bad.status_code == 400
