#!/usr/bin/env python3
"""Build a static training bundle from the live catalog and two comparable archives."""

import argparse
from html import unescape
import json
from pathlib import Path
import re

LABELS = {
    'AbilityCooldown': 'Перезарядка', 'AbilityManaCost': 'Расход маны',
    'AbilityHealthCost': 'Расход здоровья', 'AbilityCastPoint': 'Время применения',
    'AbilityCastRange': 'Дальность применения', 'AbilityDuration': 'Длительность',
    'AbilityChargeRestoreTime': 'Восстановление заряда', 'AbilityDamage': 'Урон',
    'AttributeBaseStrength': 'Базовая сила', 'AttributeBaseAgility': 'Базовая ловкость',
    'AttributeBaseIntelligence': 'Базовый интеллект', 'AttributeStrengthGain': 'Прирост силы',
    'AttributeAgilityGain': 'Прирост ловкости', 'AttributeIntelligenceGain': 'Прирост интеллекта',
    'MovementSpeed': 'Скорость передвижения', 'bonus_all_stats': 'Бонус ко всем атрибутам',
    'bonus_damage': 'Дополнительный урон', 'damage': 'Урон', 'radius': 'Радиус',
    'duration': 'Длительность', 'cooldown': 'Перезарядка', 'mana_cost': 'Расход маны',
    'cast_range': 'Дальность применения', 'cost': 'Цена', 'blink_range': 'Дальность скачка',
    'blink_damage_cooldown': 'Блокировка после урона', 'damage_per_second': 'Урон в секунду',
    'speed_bonus': 'Бонус к скорости', 'heal_amount': 'Лечение', 'damage_reduction': 'Снижение урона',
    'cast_point': 'Время применения', 'channel_time': 'Время поддержания',
    'health_cost': 'Расход здоровья', 'gold_cost': 'Расход золота',
    'max_time_in_belly': 'Максимальное время внутри',
    'max_heal_reduction_pct': 'Предел снижения лечения', 'bonus_armor': 'Дополнительная броня',
}
ICONS = 'https://cdn.cloudflare.steamstatic.com/apps/dota2/images/dota_react/'
UNITS = {'seconds': ' с', 'mana': ' маны', 'percent': '%', 'gold': ' золота'}
MECHANIC_LABELS = (
    ('castType', 'Применение', {'aura': 'Аура', 'no_target': 'Ненаправленная', 'unit_target': 'На юнита',
                               'point_target': 'В точку', 'area': 'На область', 'channeled': 'Прерываемая',
                               'toggle': 'Переключаемая', 'autocast': 'Автоприменение', 'passive': 'Пассивная'}),
    ('affects', 'Действует на', {
        'allied_units_buildings': 'Союзных существ и постройки', 'allied_units': 'Союзных существ',
        'allied_heroes_buildings': 'Союзных героев и постройки', 'allied_heroes': 'Союзных героев',
        'allied_creeps': 'Союзных крипов', 'allied_team': 'Союзников',
        'enemy_units_buildings': 'Вражеских существ и постройки', 'enemy_units': 'Вражеских существ',
        'enemy_heroes_buildings': 'Вражеских героев и постройки', 'enemy_heroes': 'Вражеских героев',
        'enemy_creeps': 'Вражеских крипов', 'enemy_team': 'Врагов', 'heroes': 'Героев', 'units': 'Существ',
    }),
    ('damageType', 'Тип урона', {'physical': 'Физический', 'magical': 'Магический', 'pure': 'Чистый',
                                'hp_removal': 'Снятие здоровья'}),
    ('dispellable', 'Развеивание', {'strong_only': 'Только сильное', 'yes': 'Можно развеять', 'no': 'Нельзя развеять'}),
    ('debuffImmunity', 'Иммунитет к эффектам', {
        'yes': 'Проходит', 'no': 'Не проходит', 'allies_only': 'Только у союзников',
    }),
)
UPGRADE_LABELS = {'shard': 'Shard', 'scepter': 'Scepter'}
DECKS = ('items', 'heroes', 'abilities', 'innates')
HERO_ATTRIBUTES = {'strength': 'Сила', 'agility': 'Ловкость', 'intelligence': 'Интеллект',
                   'universal': 'Универсальный'}



def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def plain(text):
    text = unescape(re.sub(r'<[^>]+>', '', text))
    return re.sub(r'(?:\s*·\s*)+', '\n', text).strip()


def display(value):
    if isinstance(value, list):
        return ' / '.join(display(part) for part in value)
    if value is None:
        return '—'
    return str(value).replace('.', ',') if isinstance(value, float) else str(value)


def stat_rows(stats, prefix=""):
    for key, stat in stats.items():
        heading = stat.get('label') or LABELS.get(key)
        if heading:
            heading = heading.capitalize() if heading.isupper() else heading
            yield [prefix + heading, display(stat['value']) + UNITS.get(stat['unit'], '')]


def details_for(row):
    mechanics = row.get('mechanics', {})
    highlights = [[label, values[mechanics[key]]] for key, label, values in MECHANIC_LABELS
                  if mechanics.get(key) in values]
    if row.get('grantedBy') in UPGRADE_LABELS:
        highlights.insert(0, ['Открывается с', UPGRADE_LABELS[row['grantedBy']]])

    stats = dict(row['stats'])
    for effect in row['effects'].values():
        for key, value in effect['stats'].items():
            stats.setdefault(key, value)
    extra = list(stat_rows(stats))
    for key, upgrade in row.get('upgrades', {}).items():
        extra.extend(stat_rows(upgrade['stats'], UPGRADE_LABELS[key] + ' · '))
    return highlights, extra


def hero_card(hero_id, hero, archive):
    stats = hero['stats']
    details = []
    attribute = HERO_ATTRIBUTES.get(hero.get('primaryAttribute'))
    if attribute:
        details.append(['Основной атрибут', attribute])
    for key in ('strength', 'agility', 'intelligence'):
        base = stats.get('base_' + key)
        gain = stats.get(key + '_gain')
        if base:
            value = display(base['value'])
            if gain:
                value += f' ({gain["value"]:+g} за уровень)'.replace('.', ',')
            details.append([HERO_ATTRIBUTES[key], value])
    for key, label in (('health', 'Здоровье'), ('mana', 'Мана'),
                       ('listed_armor', 'Броня'), ('movement_speed', 'Скорость передвижения')):
        if key in stats:
            details.append([label, display(round(stats[key]['value'], 2))])

    more = []
    damage_min, damage_max = archive.get('AttackDamageMin'), archive.get('AttackDamageMax')
    if damage_min is not None and damage_max is not None:
        more.append(['Базовый урон атаки', f'{display(damage_min)}–{display(damage_max)}'])
    for key, label, unit in (
        ('attack_range', 'Дальность атаки', ''), ('magic_resistance', 'Сопротивление магии', '%'),
        ('health_regen', 'Восстановление здоровья', ' в секунду'),
        ('mana_regen', 'Восстановление маны', ' в секунду'),
    ):
        if key in stats:
            more.append([label, display(stats[key]['value']) + unit])
    short_name = hero['valveName'].removeprefix('npc_dota_hero_')
    return {'hero': hero_id, 'term': hero['name'], 'iconUrl': f'{ICONS}heroes/icons/{short_name}.png',
            'question': 'Какие стартовые характеристики у этого героя?',
            'answer': 'Характеристики на первом уровне',
            'details': details, 'more': more}


def differences(before, after, path=()):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from differences(before.get(key), after.get(key), (*path, key))
    elif before != after:
        yield path, before, after


def archive_details(before, after):
    changes = []
    for path, old, new in differences(before, after):
        # Modifier branches can contain metadata. Patch notes explain these separately.
        if not path or isinstance(old, dict) or isinstance(new, dict):
            continue
        key = path[0]
        if len(path) == 1 and key.startswith('Ability') and not isinstance(old, (int, float, list, type(None))):
            continue
        suffix = path[-1] if len(path) > 1 else 'value'
        if suffix not in {'value', 'special_bonus_shard', 'special_bonus_scepter'} and suffix.startswith('special_bonus'):
            continue
        label = LABELS.get(key, key.replace('_', ' '))
        if suffix in {'special_bonus_shard', 'special_bonus_scepter'}:
            label += ' · ' + ('Shard' if suffix.endswith('shard') else 'Scepter')
        elif suffix != 'value' and len(path) > 1:
            label += ' · ' + suffix.replace('_', ' ')
        changes.append([label, display(old) + ' → ' + display(new)])
    return changes


def patch_notes(notes):
    entities = {}
    heroes = {}

    def text(rows):
        return [plain(row['note']) for row in rows if row.get('note')]

    for group in ('items', 'neutral_items'):
        for entry in notes.get(group, []):
            entities[entry['ability_id']] = text(entry.get('ability_notes', []))
    for hero in notes.get('heroes', []):
        heroes[hero['hero_id']] = text(hero.get('hero_notes', []))
        for ability in hero.get('abilities', []):
            entities[ability['ability_id']] = text(ability.get('ability_notes', []))
    return entities, heroes


def build(catalog, before, after, notes):
    if catalog['patch'] != after['patch'] or (notes and notes.get('patch_number') != after['patch']):
        raise ValueError('Version mismatch between catalog, archive and patch notes')
    entity_notes, hero_notes = patch_notes(notes)
    bundle = {
        'version': after['patch'], 'previousPatch': before['patch'],
        'patchUrl': f'https://www.dota2.com/patches/{after["patch"]}',
        'comparisonUrl': f'https://github.com/dotabuff/d2vpkr/compare/{before["revision"]}...{after["revision"]}',
        'heroes': {key: value['name'] for key, value in catalog['heroes'].items()},
        'all': {key: [] for key in DECKS},
        'patch': {key: [] for key in DECKS},
    }

    def add(section, archive_group, row, hero=None):
        blocks = [plain(effect['description']) for effect in row['effects'].values()]
        for key, upgrade in row.get('upgrades', {}).items():
            blocks.append(f'{key.title()} · ' + plain(upgrade['description']))
        summary = '\n\n'.join(text for text in dict.fromkeys(blocks) if text)
        details, more = details_for(row)
        name = row['valveName']
        card = {'term': row['name'], 'question': 'Что делает эта способность?' if hero else 'Какой эффект даёт этот предмет?',
                'answer': summary or ('Параметры из каталога' if details or more else 'В игровом каталоге нет описания.'),
                'details': details, 'more': more}
        if hero:
            card['hero'] = hero
            card['iconUrl'] = f'{ICONS}abilities/{name}.png'
        else:
            card['iconUrl'] = f'{ICONS}items/{name.removeprefix("item_")}.png'
        bundle['all'][section].append(card)

        old = before[archive_group].get(name)
        new = after[archive_group].get(name)
        official = entity_notes.get(row['valveId'], [])
        if old is not None and new is not None and old != new:
            delta = archive_details(old, new)
        elif new is not None and old is None:
            delta = [['Запись в каталоге', 'Добавлена']]
        else:
            delta = []
        if delta or official:
            bundle['patch'][section].append(card | {
                'question': 'Что изменилось в этом патче?',
                'answer': '\n'.join(official) or 'Изменения в игровых параметрах',
                'details': delta + details,
            })

    for row in catalog['items'].values():
        add('items', 'items', row)
    for hero_id, hero in catalog['heroes'].items():
        for ability_id in hero['abilityIds']:
            row = catalog['abilities'][ability_id]
            deck = 'innates' if row['kind'] == 'innate' else 'abilities'
            add(deck, 'abilities', row, hero_id)
        old = before['heroes'].get(hero['valveName'], {})
        new = after['heroes'].get(hero['valveName'], {})
        card = hero_card(hero_id, hero, new)
        if card['details'] or card['more']:
            bundle['all']['heroes'].append(card)
        delta = archive_details(old, new) if old and new else []
        official = hero_notes.get(hero['valveId'], [])
        if delta or official:
            deck = 'heroes' if delta else 'abilities'
            bundle['patch'][deck].append({
                'hero': hero_id, 'term': hero['name'], 'iconUrl': card['iconUrl'],
                'question': 'Что изменилось у героя в этом патче?',
                'answer': '\n'.join(official) or 'Изменения в параметрах героя', 'details': delta,
            })
    for mode in ('all', 'patch'):
        for cards in bundle[mode].values():
            cards.sort(key=lambda card: (bundle['heroes'].get(card.get('hero'), '').casefold(), card['term'].casefold()))
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalog', type=Path)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    parser.add_argument('--notes', type=Path)
    parser.add_argument('--output', type=Path, default=Path('data/training.js'))
    args = parser.parse_args()
    bundle = build(read(args.catalog), read(args.before), read(args.after), read(args.notes) if args.notes else {})
    args.output.write_text('globalThis.dotaCards = ' + json.dumps(bundle, ensure_ascii=False, separators=(',', ':')) + ';\n',
                           encoding='utf-8')
    for mode in ('all', 'patch'):
        print(mode, {key: len(rows) for key, rows in bundle[mode].items()})


if __name__ == '__main__':
    main()
