#!/usr/bin/env python3
"""Download the Dota 2 catalog, validate it and compare it with a previous snapshot."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from html import unescape
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
FEED = "https://www.dota2.com/datafeed/"
MIRROR = "https://raw.githubusercontent.com/dotabuff/d2vpkr/"
MIRROR_HEAD = "https://api.github.com/repos/dotabuff/d2vpkr/git/ref/heads/master"
GROUPS = ("heroes", "abilities", "items", "enchantments", "enchantmentPools")
ATTRIBUTES = ("strength", "agility", "intelligence", "universal")
HERO_PREFIX = "npc_dota_hero_"
ID_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
PLACEHOLDER = re.compile(r"%([a-zA-Z0-9_]+)%|\{s:([a-zA-Z0-9_]+)\}")
HERO_STATS = {
    "str_base": ("base_strength", "points"),
    "agi_base": ("base_agility", "points"),
    "int_base": ("base_intelligence", "points"),
    "str_gain": ("strength_gain", "points_per_hero_level"),
    "agi_gain": ("agility_gain", "points_per_hero_level"),
    "int_gain": ("intelligence_gain", "points_per_hero_level"),
    "armor": ("listed_armor", "points"),
    "max_health": ("health", "points"),
    "max_mana": ("mana", "mana"),
    "movement_speed": ("movement_speed", "distance_per_second"),
    "attack_range": ("attack_range", "distance"),
    "magic_resistance": ("magic_resistance", "percent"),
    "damage_min": ("damage_min", "points"),
    "damage_max": ("damage_max", "points"),
    "health_regen": ("health_regen", "points_per_second"),
    "mana_regen": ("mana_regen", "mana_per_second"),
}
ABILITY_STATS = {
    "cooldowns": ("cooldown", "seconds"),
    "mana_costs": ("mana_cost", "mana"),
    "cast_ranges": ("cast_range", "distance"),
    "cast_points": ("cast_point", "seconds"),
    "channel_times": ("channel_time", "seconds"),
    "durations": ("duration", "seconds"),
    "health_costs": ("health_cost", "points"),
    "gold_costs": ("gold_cost", "gold"),
}
# The public Valve datafeed uses enum values, not localized labels.
MECHANIC_VALUES = {
    "damage": ("damageType", {1: "physical", 2: "magical", 4: "pure", 8: "hp_removal"}),
    "dispellable": ("dispellable", {1: "strong_only", 2: "yes", 3: "no"}),
    "immunity": ("debuffImmunity", {1: "yes", 2: "no", 3: "yes", 4: "no", 5: "allies_only"}),
}
SPECIAL_UNITS = {
    "duration": "seconds", "radius": "distance", "bonus_linger_duration": "seconds",
    "armor_pct_as_strength": "percent", "bonus_armor": "points", "armor_bonus": "points",
    "armor_per_stack": "points", "damage": "points", "damage_per_second": "points_per_second",
    "slow": "percent", "trigger_attacks": "count", "debuff_duration": "seconds",
    "damage_reduction": "percent", "max_stacks": "count", "speed_bonus": "percent",
    "speed_duration": "seconds", "speed_aoe": "distance", "blink_range": "distance",
    "blink_range_clamp": "distance", "blink_damage_cooldown": "seconds",
    "damage_return_hero": "points", "damage_return_creep": "points",
    "max_time_in_belly": "seconds", "impact_damage": "points",
    "jump_horizontal_distance": "distance", "point_blank_range": "distance",
    "distance_threshold_min": "distance", "distance_threshold_max": "distance",
    "damage_amp_min": "percent", "damage_amp_max": "percent", "target_heal": "points",
    "projectile_count": "count",
}
ENCHANT_UNITS = {
    "movement_speed": "distance_per_second", "max_mana": "mana", "evasion": "percent",
    "mana_regen": "mana_per_second", "magic_res": "percent", "manacost_reduction": "percent",
    "bonus_attack_speed": "points", "bonus_night_vision": "distance", "bonus_attack_range": "distance",
    "bonus_attack_range_melee": "distance", "health_bonus": "points", "health_regen": "points_per_second",
    "lifesteal": "percent", "bonus_damage": "points", "armor": "points", "knockback_resist": "percent",
}


def fetch(url):
    request = Request(url, headers={"User-Agent": "DotaQuizletCatalog/1.0"})
    for delay in (1, 2, 4, None):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read().decode("utf-8-sig")
        except HTTPError as error:
            if error.code not in {408, 429, 500, 502, 503, 504} or delay is None:
                raise RuntimeError(f"{url}: HTTP {error.code}") from error
            retry_after = error.headers.get("Retry-After", "")
            if retry_after.isdigit():
                delay = min(60, max(delay, int(retry_after)))
        except (URLError, TimeoutError, ConnectionError) as error:
            if delay is None:
                raise RuntimeError(f"{url}: {error}") from error
        time.sleep(delay)


def fetch_json(url):
    try:
        return json.loads(fetch(url))
    except ValueError as error:
        raise RuntimeError(f"{url}: invalid JSON") from error


def valve(endpoint, **params):
    url = f"{FEED}{endpoint}?{urlencode(params)}"
    response = fetch_json(url)
    if endpoint == "patchnoteslist":
        if not response.get("success") or not response.get("patches"):
            raise RuntimeError(f"{url}: empty patch list")
        return response["patches"]
    result = response.get("result", {})
    if result.get("status", 1) != 1 or not result.get("data"):
        raise RuntimeError(f"{url}: unsuccessful Valve response")
    return result["data"]


def current_patch():
    patches = valve("patchnoteslist", language="english")
    return max(patches, key=lambda patch: patch["patch_timestamp"])["patch_number"]


# KeyValues allows repeated keys, including the repeated "item" entries in shops.txt.
KV_TOKEN = re.compile(r'\s+|//[^\n]*|"(?:[^"\\]|\\.)*"|[{}]|[^\s{}"]+')


def parse_keyvalues(text):
    tokens = iter(match.group() for match in KV_TOKEN.finditer(text)
                  if not match.group().isspace() and not match.group().startswith("//"))

    def read_block(nested=False):
        entries = []
        for key in tokens:
            if key == "}" and nested:
                return entries
            value = next(tokens, None)
            if key in {"{", "}"} or value in {None, "}"}:
                raise ValueError("unbalanced KeyValues")
            entries.append((key.strip('"'), read_block(True) if value == "{" else value.strip('"')))
        if nested:
            raise ValueError("unclosed KeyValues block")
        return entries

    return dict(read_block())


def read_pools(neutral_text, shop_text):
    raw_tiers = dict(parse_keyvalues(neutral_text)["neutral_items"])["neutral_tiers"]
    neutral_items, enchantment_pools = {}, {}
    enchantment_tiers = defaultdict(set)
    for tier, entry in raw_tiers:
        if not tier.isdigit() or int(tier) < 1:
            raise ValueError(f"invalid neutral tier: {tier}")
        groups = dict(entry)
        for _, pool in groups["item_pools"]:
            for name, _ in dict(pool)["items"]:
                if name in neutral_items and neutral_items[name] != int(tier):
                    raise ValueError(f"{name} belongs to more than one neutral tier")
                neutral_items[name] = int(tier)
        enchantment_pools[tier] = {"global": []}
        for group, options in groups["enhancements"]:
            enchantment_pools[tier][group] = [name for name, _ in options]
            for name, _ in options:
                enchantment_tiers[name].add(int(tier))
    shops = parse_keyvalues(shop_text)["dota_shops"]
    shop_items = {name for _, section in shops if isinstance(section, list)
                  for key, name in section if key == "item" and isinstance(name, str)}
    if not shop_items or not neutral_items or not enchantment_tiers:
        raise ValueError("shop or neutral pools are empty")
    return shop_items, neutral_items, enchantment_pools, enchantment_tiers


def index_entries(entries):
    by_name = {}
    seen_ids = set()
    for entry in entries:
        name, valve_id = entry["name"], entry["id"]
        if name in by_name or valve_id in seen_ids:
            raise ValueError(f"duplicate source identity: {name} ({valve_id})")
        by_name[name] = entry
        seen_ids.add(valve_id)
    if not by_name:
        raise ValueError("empty Valve index")
    return by_name


def entity_detail(request):
    endpoint, parameter, group, entry, language = request
    rows = valve(endpoint, **{parameter: entry["id"], "language": language})[group]
    matches = [row for row in rows if row["id"] == entry["id"] and row["name"] == entry["name"]]
    if len(matches) != 1:
        raise ValueError(f'{endpoint}: expected one matching record for {entry["name"]}')
    return matches[0]


def identity(entry):
    return {"name": entry.get("name_english_loc") or entry.get("name_loc") or entry["name"],
            "valveId": entry["id"], "valveName": entry["name"]}


def scalar_stat(unit, value):
    return {"unit": unit, "value": round(value, 6)}


def vector_stat(unit, values, max_level, label, warnings):
    if not values:
        return None
    if len(values) == 1 or len(set(values)) == 1:
        return scalar_stat(unit, values[0])
    if len(values) != max_level:
        warnings.append(f"{label}: {len(values)} значений для {max_level} уровней, поле пропущено")
        return None
    return {"unit": unit, "value": [round(value, 6) for value in values]}


def special_values(entry):
    return {special["name"]: special for special in entry.get("special_values", [])}


def contextual_values(special, upgrade):
    return special.get(f"values_{upgrade}") or special.get("values_float", [])


def mechanics(entry):
    result = {}
    for field, (key, values) in MECHANIC_VALUES.items():
        value = values.get(entry.get(field))
        if value is not None:
            result[key] = value

    behavior = int(entry.get("behavior", 0))
    cast_type = next((name for bit, name in (
        (65536, "aura"), (4, "no_target"), (8, "unit_target"), (16, "point_target"),
        (32, "area"), (128, "channeled"), (512, "toggle"), (4096, "autocast"), (2, "passive"),
    ) if behavior & bit), None)
    if cast_type:
        result["castType"] = cast_type

    team = entry.get("target_team")
    targets = entry.get("target_type", 0)
    if team in (1, 2):
        side = "allied" if team == 1 else "enemy"
        group = {7: "units_buildings", 3: "units", 5: "heroes_buildings", 1: "heroes", 2: "creeps"}
        result["affects"] = f'{side}_{group.get(targets & 7, "team")}'
    elif team == 3:
        result["affects"] = "heroes" if targets & 1 else "units"
    return result


def ability_stats(entry, max_level, warnings):
    result = {}
    for field, (key, unit) in ABILITY_STATS.items():
        values = entry.get(field, [])
        if any(values):
            stat = vector_stat(unit, values, max_level, f'{entry["name"]}.{key}', warnings)
            if stat is not None:
                result[key] = stat
    return result


def tooltip(text, specials, upgrade=None):
    def substitute(match):
        key = match.group(1) or match.group(2)
        special = specials.get(key, {})
        values = contextual_values(special, upgrade)
        if not values:
            return match.group()
        return "/".join(format(value, ".7g") for value in values)

    plain = re.sub(r"<(?:br\b[^>]*|/h[1-6]|/p|/li)\s*/?>", " · ", text or "", flags=re.I)
    plain = unescape(re.sub(r"<[^>]*>", "", plain))
    plain = PLACEHOLDER.sub(substitute, plain).replace("%%", "%")
    return " ".join(plain.split()).strip(" ·")


def mapped_specials(specials, max_level, label, warnings, upgrade=None, *, overrides_only=False):
    result = {}
    for key, special in specials.items():
        if not ID_PATTERN.fullmatch(key):
            continue
        unit = SPECIAL_UNITS.get(key, "number")
        if special.get("is_percentage"):
            unit = "percent"
        elif key.endswith("_duration"):
            unit = "seconds"
        elif key == "impact_radius" or key.endswith("_radius"):
            unit = "distance"
        values = contextual_values(special, upgrade)
        if not values or (overrides_only and values == special.get("values_float", [])):
            continue
        stat = vector_stat(unit, values, max_level, f"{label}.{key}", warnings)
        if stat is not None:
            heading = tooltip(special.get("heading_loc"), specials, upgrade).rstrip(': ').strip()
            if heading and '$' not in heading and not PLACEHOLDER.search(heading):
                stat["label"] = heading
            result[key] = stat
    return result


def normalized_effect(entry, specials, max_level, warnings, granted_by=None):
    description = tooltip(entry.get("desc_loc"), specials, granted_by)
    if not description:
        return {}
    if PLACEHOLDER.search(description):
        warnings.append(f"{entry['name']}: в подсказке остались переменные Valve")
    behavior = int(entry.get("behavior", 0))
    return {"tooltip": {
        "trigger": "passive" if behavior & 2 else "activation",
        "description": description,
        "stats": mapped_specials(specials, max_level, entry["name"], warnings, granted_by),
    }}


def normalize_ability(entry, warnings):
    if entry["ability_is_innate"]:
        kind = "innate"
    elif entry.get("ability_is_granted_by_shard") or entry.get("ability_is_granted_by_scepter"):
        kind = "granted"
    else:
        kind = "ultimate" if entry["type"] == 1 else "basic"
    max_level = entry["max_level"]
    granted_by = next((name for name in ("shard", "scepter")
                       if entry.get(f"ability_is_granted_by_{name}")), None)
    specials = special_values(entry)
    normalized = identity(entry) | {
        "kind": kind, "maxLevel": max_level, "stats": ability_stats(entry, max_level, warnings),
        "effects": normalized_effect(entry, specials, max_level, warnings, granted_by),
        "mechanics": mechanics(entry),
    }
    if granted_by:
        normalized["grantedBy"] = granted_by
    upgrades = {}
    for upgrade in ("shard", "scepter"):
        if upgrade == granted_by:
            continue
        description = tooltip(entry.get(f"{upgrade}_loc"), specials, upgrade)
        if description:
            if PLACEHOLDER.search(description):
                warnings.append(f"{entry['name']}.{upgrade}: в подсказке остались переменные Valve")
            upgrades[upgrade] = {
                "description": description,
                "stats": mapped_specials(specials, max_level, f'{entry["name"]}.{upgrade}',
                                         warnings, upgrade, overrides_only=True),
            }
        elif entry.get(f"ability_has_{upgrade}"):
            warnings.append(f"{entry['name']}.{upgrade}: фид не вернул описание улучшения")
    if upgrades:
        normalized["upgrades"] = upgrades
    return normalized


def normalize_item(entry, tiers, warnings):
    key = entry["name"]
    row = identity(entry) | {
        "kind": "neutral" if key in tiers else "regular", "stats": ability_stats(entry, 1, warnings),
        "mechanics": mechanics(entry),
    }
    if key in tiers:
        tier = tiers[key]
        if entry["item_neutral_tier"] != tier - 1:
            raise ValueError(f"{key}: tier in the Valve feed differs from the game files")
        row["tier"] = tier
    if entry.get("item_cost"):
        row["stats"]["cost"] = scalar_stat("gold", entry["item_cost"])
    row["effects"] = normalized_effect(entry, special_values(entry), 1, warnings)
    return row


def normalize_enchantment(entry, tiers, warnings):
    tier_numbers = sorted(tiers)
    stats_by_tier = {str(tier): {} for tier in tier_numbers}
    for key, special in special_values(entry).items():
        values = special["values_float"]
        if not values:
            continue
        unit = "percent" if special.get("is_percentage") else ENCHANT_UNITS.get(key)
        if unit is None:
            # Valve does not expose a unit for every numeric field. Do not silently label it as points.
            unit = "number"
            warnings.append(f"{entry['name']}.{key}: фид не указал единицу измерения")
        if len(values) == 1:
            values = values * len(tier_numbers)
        if len(values) != len(tier_numbers):
            raise ValueError(f"{entry['name']}.{key}: cannot align {len(values)} values with tiers {tier_numbers}")
        for tier, value in zip(tier_numbers, values):
            if value:
                stats_by_tier[str(tier)][key] = scalar_stat(unit, value)
    return identity(entry) | {"statsByTier": stats_by_tier}


def choose(selection, available, prefix=""):
    if not selection:
        return sorted(available)
    names = {name if name in available else prefix + name for name in selection}
    missing = names - set(available)
    if missing:
        raise ValueError(f"unknown selection: {', '.join(sorted(missing))}")
    return sorted(names)


def build_catalog(args, previous, warnings):
    patch = current_patch()
    revision = args.mirror_revision or fetch_json(MIRROR_HEAD)["object"]["sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid mirror revision")
    mirror = f"{MIRROR}{revision}/dota/scripts/"
    neutral_url = mirror + "npc/neutral_items.txt"
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        neutrals = pool.submit(fetch, neutral_url)
        shops = pool.submit(fetch, mirror + "shops.txt")
        roster = pool.submit(valve, "herolist", language=args.language)
        item_index = pool.submit(valve, "itemlist", language=args.language)
        shop_ids, neutral_tiers, pools, enchantment_tiers = read_pools(neutrals.result(), shops.result())
        roster = index_entries(roster.result()["heroes"])
        item_index = index_entries(item_index.result()["itemabilities"])
        hero_names = choose(args.hero, roster, HERO_PREFIX)
        item_names = choose(args.item, shop_ids | neutral_tiers.keys(), "item_")
        used_tiers = {str(neutral_tiers[name]) for name in item_names if name in neutral_tiers}
        pools = {tier: groups for tier, groups in pools.items() if tier in used_tiers}
        enchantment_names = sorted({name for groups in pools.values() for ids in groups.values() for name in ids})
        missing = (set(item_names) | set(enchantment_names)) - item_index.keys()
        if missing:
            raise ValueError(f"game-file items missing from Valve index: {', '.join(sorted(missing))}")
        hero_requests = [("herodata", "hero_id", "heroes", roster[name], args.language) for name in hero_names]
        item_requests = [("itemdata", "item_id", "items", item_index[name], args.language)
                         for name in item_names + enchantment_names]
        print(f"Загружаю {len(hero_requests)} героев и {len(item_requests)} предметов и чар для {patch}...", file=sys.stderr)
        requests = hero_requests + item_requests
        details = []
        for detail in pool.map(entity_detail, requests):
            details.append(detail)
            if len(details) % 50 == 0:
                print(f"Получено {len(details)} / {len(requests)} записей...", file=sys.stderr)
    if current_patch() != patch:
        raise ValueError("Valve changed the patch while the import was running. Run the import again.")

    catalog = {group: {} for group in GROUPS} | {
        "schemaVersion": 2, "patch": patch, "enchantmentPools": pools,
        "sources": {"valveDatafeed": FEED, "neutralPools": neutral_url, "language": args.language,
                    "retrievedOn": datetime.now(timezone.utc).date().isoformat()},
    }
    previous_ids = {group: {value["valveId"]: key for key, value in (previous or {}).get(group, {}).items()}
                    for group in GROUPS if group != "enchantmentPools"}
    key_by_valve_name = {}
    for detail in details[:len(hero_requests)]:
        key = previous_ids["heroes"].get(detail["id"], detail["name"].removeprefix(HERO_PREFIX))
        abilities = detail["abilities"]
        if not abilities:
            raise ValueError(f'{detail["name"]}: no abilities in Valve feed')
        ability_ids = []
        for raw in abilities:
            normalized = normalize_ability(raw, warnings)
            ability_key = previous_ids["abilities"].get(raw["id"], raw["name"])
            insert(catalog["abilities"], ability_key, normalized)
            if ability_key not in ability_ids:
                ability_ids.append(ability_key)
        attr = detail["primary_attr"]
        if attr not in range(len(ATTRIBUTES)):
            raise ValueError(f'{detail["name"]}: unknown primary attribute {attr}')
        hero_stats = {key: scalar_stat(unit, detail[field]) for field, (key, unit) in HERO_STATS.items()
                      if field in detail}
        insert(catalog["heroes"], key, identity(detail) | {
            "primaryAttribute": ATTRIBUTES[attr], "stats": hero_stats, "abilityIds": ability_ids,
        })
    for detail in details[len(hero_requests):]:
        name = detail["name"]
        if name in enchantment_names:
            group = "enchantments"
            row = normalize_enchantment(detail, enchantment_tiers[name], warnings)
        else:
            group = "items"
            row = normalize_item(detail, neutral_tiers, warnings)
        key = previous_ids[group].get(detail["id"], name)
        insert(catalog[group], key, row)
        key_by_valve_name[name] = key
    catalog["enchantmentPools"] = {
        tier: {group: [key_by_valve_name[name] for name in ids] for group, ids in groups.items()}
        for tier, groups in pools.items()
    }
    return catalog


def insert(entries, key, value):
    if key in entries and entries[key] != value:
        raise ValueError(f"{key}: conflicting source records")
    entries[key] = value


def validate_snapshot(catalog, validator):
    validator.validate(catalog)
    for group in GROUPS[:-1]:
        ids = [row["valveId"] for row in catalog[group].values()]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{group}: duplicate Valve IDs")
    for hero in catalog["heroes"].values():
        if set(hero["abilityIds"]) - catalog["abilities"].keys():
            raise ValueError(f'{hero["valveName"]}: missing referenced abilities')
    for item in catalog["items"].values():
        if item["kind"] == "neutral" and str(item["tier"]) not in catalog["enchantmentPools"]:
            raise ValueError(f'{item["valveName"]}: missing enchantment pool for its tier')
    for tier, groups in catalog["enchantmentPools"].items():
        for key in {key for ids in groups.values() for key in ids}:
            row = catalog["enchantments"].get(key)
            if row is None or tier not in row["statsByTier"]:
                raise ValueError(f"/enchantmentPools/{tier}: missing stats for {key}")


def changes(before, after, path=""):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            pointer = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before:
                yield "add", pointer, None, after[key]
            elif key not in after:
                yield "remove", pointer, before[key], None
            else:
                yield from changes(before[key], after[key], pointer)
    elif before != after:
        yield "change", path, before, after


def display_diff(previous, catalog, limit):
    if previous is None:
        print(f'Первый снимок, патч {catalog["patch"]}.')
        return
    print(f'Патч {previous["patch"]} → {catalog["patch"]}')
    diff = list(changes({key: previous[key] for key in GROUPS}, {key: catalog[key] for key in GROUPS}))
    counts = Counter(op for op, *_ in diff)
    if not diff:
        print("Игровые поля совпадают.")
        return
    print(f'Добавлено: {counts["add"]}, удалено: {counts["remove"]}, изменено: {counts["change"]}.')
    for op, pointer, old, new in (diff[:limit] if limit else diff):
        symbol = {"add": "+", "remove": "-", "change": "~"}[op]
        line = f"{symbol} {pointer}"
        if op == "change":
            line += f"  {json.dumps(old, ensure_ascii=False)} → {json.dumps(new, ensure_ascii=False)}"
        elif not isinstance(old if op == "remove" else new, dict):
            line += f"  {json.dumps(old if op == 'remove' else new, ensure_ascii=False)}"
        print(line)
    if limit and len(diff) > limit:
        print(f"Ещё {len(diff) - limit} изменений. --limit 0 покажет все.")


def read_if_exists(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


@contextmanager
def output_lock(path):
    lock = path.with_name(path.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        raise ValueError(f"snapshot write locked: {lock}") from error
    try:
        os.close(descriptor)
        yield
    finally:
        lock.unlink()


def write_snapshot(path, catalog, initial_output):
    path.parent.mkdir(parents=True, exist_ok=True)
    with output_lock(path):
        if read_if_exists(path) != initial_output:
            raise ValueError(f"{path} changed during import. Run the import again.")
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
                temp_path = Path(handle.name)
                json.dump(catalog, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="snapshot path (default: data/catalog.json)")
    parser.add_argument("--previous", type=Path, help="compare against this snapshot instead of --output")
    parser.add_argument("--dry-run", action="store_true", help="download, validate and compare without writing")
    parser.add_argument("--hero", action="append", default=[], help="import selected hero (repeatable, e.g. axe)")
    parser.add_argument("--item", action="append", default=[], help="import selected item (repeatable, e.g. blink)")
    parser.add_argument("--language", default="russian", help="Valve tooltip language (default: russian)")
    parser.add_argument("--mirror-revision", help="pin the audited 40-character game-files Git revision")
    parser.add_argument("--workers", type=int, default=6, choices=range(1, 13), metavar="1–12")
    parser.add_argument("--limit", type=int, default=50, help="maximum displayed diff lines; 0 shows all")
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit must be nonnegative")
    if (args.hero or args.item) and args.output is None and not args.dry_run:
        parser.error("filtered imports require --output")
    output = args.output or ROOT / "data" / "catalog.json"

    try:
        schema = json.loads((ROOT / "data" / "catalog.v2.schema.json").read_text())
        validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
        initial_output = read_if_exists(output)
        previous_bytes = args.previous.read_bytes() if args.previous is not None else initial_output
        previous = json.loads(previous_bytes) if previous_bytes is not None else None
        if previous is not None:
            validate_snapshot(previous, validator)
        warnings = []
        catalog = build_catalog(args, previous, warnings)
        validate_snapshot(catalog, validator)
        display_diff(previous, catalog, args.limit)
        print(f'Герои: {len(catalog["heroes"])}, способности: {len(catalog["abilities"])}, '
              f'предметы: {len(catalog["items"])}, чары: {len(catalog["enchantments"])}.')
        for warning in sorted(set(warnings)):
            print(f"Примечание: {warning}", file=sys.stderr)
        if not args.dry_run:
            write_snapshot(output, catalog, initial_output)
            print(f"Снимок записан в {output}.")
        return 0
    except ValidationError as error:
        print(f"Ошибка схемы: {error.json_path}: {error.message}", file=sys.stderr)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        print(f"Импорт прерван: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
