"""
Description: Player identity auditing, canonical group lookup, and playstyle fingerprinting for Poker Now logs.
Source Data: Raw Poker Now CSV logs in data-lake/01_Bronze/poker/ and player_groups.json.
Outputs: Lookup dictionaries, overlap/conflict audit reports, and ranked candidate group suggestions.
"""
import datetime
import json
import math
import os
import re
from statistics import median

_PID_PATTERN = re.compile(r'"([^"]+?)\s*@\s*([^"]+)"')
_AUTH_LINK_PATTERN = re.compile(r'changed the ID from (\S+) to (\S+) because authenticated login')


def _default_player_groups_path() -> str:
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        'player_groups.json',
    )


def _load_grouped(grouped: dict = None) -> dict:
    if grouped is not None:
        return grouped
    with open(_default_player_groups_path(), 'r', encoding='utf-8') as f:
        return json.load(f)


def _iter_log_files(path: str) -> tuple[str, list[str]]:
    if os.path.isfile(path):
        return os.path.dirname(path), [os.path.basename(path)]
    return path, sorted(f for f in os.listdir(path) if f.endswith('.csv'))


def get_player_lookup(path: str, grouped: dict = None) -> dict:
    """Read poker log CSVs and return a mapping of player IDs to known names."""
    from poker.utils.functions import read_csv
    folder, files = _iter_log_files(path)

    raw_lookup: dict[str, list[str]] = {}
    for file in files:
        for row in read_csv(folder, file):
            entry = row.get('entry', '')
            for name, pid in _PID_PATTERN.findall(entry):
                name = name.strip()
                pid = pid.strip()
                if pid not in raw_lookup:
                    raw_lookup[pid] = []
                if name not in raw_lookup[pid]:
                    raw_lookup[pid].append(name)

    if grouped is None:
        return raw_lookup

    grouped_ids = {pid for ids in grouped.values() for pid in ids}
    merged: dict[str, dict] = {}
    for canonical_name, ids in grouped.items():
        all_names = []
        for pid in ids:
            for display_name in raw_lookup.get(pid, []):
                if display_name not in all_names:
                    all_names.append(display_name)
        merged[canonical_name] = {'ids': list(ids), 'names': all_names}

    for pid, names in raw_lookup.items():
        if pid not in grouped_ids:
            merged[pid] = {'ids': [pid], 'names': names}

    return merged


def audit_player_groups(path: str, grouped: dict = None) -> dict:
    """Validate player_groups against same-hand, same-game overlap, and authenticated login links."""
    from poker.utils.functions import read_csv
    grouped = _load_grouped(grouped)
    id_to_group = {pid: name for name, ids in grouped.items() for pid in ids}
    folder, files = _iter_log_files(path)

    pid_names: dict[str, set] = {}
    pid_games: dict[str, dict[str, list[int]]] = {}
    same_hand_conflicts = []
    authenticated_links = []
    link_conflicts = []

    for fname in files:
        hand_num = 0
        for row in read_csv(folder, fname)[::-1]:
            entry = row.get('entry', '').strip()
            if entry.startswith('-- starting hand #'):
                hand_num = int(entry.replace('-- starting hand #', '').split('(')[0].strip())
                continue
            auth_m = _AUTH_LINK_PATTERN.search(entry)
            if auth_m:
                old_id, new_id = auth_m.group(1), auth_m.group(2)
                authenticated_links.append((fname, old_id, new_id))
                old_grp, new_grp = id_to_group.get(old_id), id_to_group.get(new_id)
                if old_grp and new_grp and old_grp != new_grp:
                    link_conflicts.append((fname, old_id, old_grp, new_id, new_grp))
            for name, pid in _PID_PATTERN.findall(entry):
                pid_names.setdefault(pid.strip(), set()).add(name.strip())
            if entry.startswith('Player stacks: '):
                pids_in_hand = [p.strip() for _, p in _PID_PATTERN.findall(entry)]
                seen_groups: dict[str, str] = {}
                for pid in pids_in_hand:
                    pid_games.setdefault(pid, {}).setdefault(fname, [hand_num, hand_num])
                    rng = pid_games[pid][fname]
                    rng[0] = min(rng[0], hand_num)
                    rng[1] = max(rng[1], hand_num)
                    grp = id_to_group.get(pid)
                    if grp:
                        if grp in seen_groups and seen_groups[grp] != pid:
                            same_hand_conflicts.append((fname, hand_num, grp, seen_groups[grp], pid))
                        seen_groups[grp] = pid

    same_game_overlaps = []
    for grp, ids in grouped.items():
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                common_games = set(pid_games.get(a, {})) & set(pid_games.get(b, {}))
                for fname in sorted(common_games):
                    a_min, a_max = pid_games[a][fname]
                    b_min, b_max = pid_games[b][fname]
                    if a_min <= b_max and b_min <= a_max:
                        same_game_overlaps.append((fname, grp, a, (a_min, a_max), b, (b_min, b_max)))

    auth_suggestions = {}
    for _, old_id, new_id in authenticated_links:
        if old_id not in id_to_group and new_id in id_to_group:
            auth_suggestions[old_id] = id_to_group[new_id]
        elif new_id not in id_to_group and old_id in id_to_group:
            auth_suggestions[new_id] = id_to_group[old_id]

    unmapped = {}
    for pid, names in sorted(pid_names.items()):
        if pid not in id_to_group:
            entry_info = {
                'names': sorted(names),
                'games': sorted(pid_games.get(pid, {})),
            }
            if pid in auth_suggestions:
                entry_info['suggested_group'] = auth_suggestions[pid]
                entry_info['reason'] = 'authenticated_login'
            unmapped[pid] = entry_info

    return {
        'same_hand_conflicts': same_hand_conflicts,
        'same_game_overlaps': same_game_overlaps,
        'authenticated_links': authenticated_links,
        'link_conflicts': link_conflicts,
        'unmapped': unmapped,
    }


def _parse_ts(raw_ts: str) -> datetime.datetime:
    return datetime.datetime.strptime(raw_ts.split('.')[0].replace('T', ' '), '%Y-%m-%d %H:%M:%S')


def suggest_player_groups(path: str, grouped: dict = None, min_hands: int = 20) -> dict:
    """Rank candidate groups for unmapped IDs using exclusions, co-player overlap, and expanded playstyle metrics."""
    from poker.utils.functions import read_csv
    grouped = _load_grouped(grouped)
    audit = audit_player_groups(path, grouped)
    id_to_group = {pid: name for name, ids in grouped.items() for pid in ids}
    folder, files = _iter_log_files(path)

    stats = {}
    pid_games = {}

    def _ensure(pid: str) -> dict:
        if pid not in stats:
            stats[pid] = {
                'hands': 0,
                'vpip_hands': 0,
                'pfr_hands': 0,
                'show_hands': 0,
                'agg': 0,
                'folds': 0,
                'passive': 0,
                'all_ins': 0,
                'decision_secs': [],
                'co_groups': set(),
            }
        return stats[pid]

    for fname in files:
        hand_num = 0
        street = 'pre'
        hand_pids = set()
        hand_vpip = set()
        hand_pfr = set()
        hand_shows = set()
        prev_ts = None

        def _flush_hand():
            if not hand_pids:
                return
            hand_groups = {id_to_group[p] for p in hand_pids if p in id_to_group}
            for p in hand_pids:
                st = _ensure(p)
                st['hands'] += 1
                if p in hand_vpip:
                    st['vpip_hands'] += 1
                if p in hand_pfr:
                    st['pfr_hands'] += 1
                if p in hand_shows:
                    st['show_hands'] += 1
                st['co_groups'].update(hand_groups - {id_to_group.get(p)})

        for row in read_csv(folder, fname)[::-1]:
            entry = row.get('entry', '').strip()
            cur_ts = _parse_ts(row['at']) if row.get('at') else None
            if entry.startswith('-- starting hand #'):
                _flush_hand()
                hand_num = int(entry.replace('-- starting hand #', '').split('(')[0].strip())
                street = 'pre'
                hand_pids = set()
                hand_vpip = set()
                hand_pfr = set()
                hand_shows = set()
                prev_ts = cur_ts
                continue
            if entry.startswith(('Flop', 'flop', 'Turn', 'turn', 'River', 'river')):
                street = 'post'
                prev_ts = cur_ts
                continue
            if entry.startswith('Player stacks: '):
                for _, p in _PID_PATTERN.findall(entry):
                    p = p.strip()
                    hand_pids.add(p)
                    rng = pid_games.setdefault(p, {}).setdefault(fname, [hand_num, hand_num])
                    rng[0] = min(rng[0], hand_num)
                    rng[1] = max(rng[1], hand_num)
                prev_ts = cur_ts
                continue

            m = _PID_PATTERN.match(entry)
            if not m:
                prev_ts = cur_ts
                continue
            pid = m.group(2).strip()
            st = _ensure(pid)
            is_action = False
            if entry.endswith(' and go all in'):
                st['all_ins'] += 1
            if ' calls ' in entry:
                hand_vpip.add(pid)
                st['passive'] += 1
                is_action = True
            elif ' bets ' in entry:
                hand_vpip.add(pid)
                st['agg'] += 1
                is_action = True
            elif ' raises to ' in entry:
                hand_vpip.add(pid)
                if street == 'pre':
                    hand_pfr.add(pid)
                st['agg'] += 1
                is_action = True
            elif entry.endswith('folds'):
                st['folds'] += 1
                st['passive'] += 1
                is_action = True
            elif entry.endswith('checks'):
                st['passive'] += 1
                is_action = True
            elif ' shows ' in entry:
                hand_shows.add(pid)

            if is_action and cur_ts is not None and prev_ts is not None:
                delta = (cur_ts - prev_ts).total_seconds()
                if 0 <= delta <= 120:
                    st['decision_secs'].append(delta)
            prev_ts = cur_ts
        _flush_hand()

    def _metrics(st: dict) -> dict:
        h = max(1, st['hands'])
        tot_act = max(1, st['agg'] + st['passive'])
        vpip = st['vpip_hands'] / h
        pfr = st['pfr_hands'] / h
        agg = st['agg'] / tot_act
        fold_rate = st['folds'] / tot_act
        all_in_rate = st['all_ins'] / h
        wtsd = st['show_hands'] / max(1, st['vpip_hands'])
        med_sec = median(st['decision_secs']) if st['decision_secs'] else 0.0
        tempo_norm = min(1.0, med_sec / 30.0)
        return {
            'vpip': round(vpip, 3),
            'pfr': round(pfr, 3),
            'agg': round(agg, 3),
            'fold_rate': round(fold_rate, 3),
            'all_in_rate': round(all_in_rate, 3),
            'wtsd': round(wtsd, 3),
            'median_decision_sec': round(med_sec, 1),
            '_vec': (vpip, pfr, agg, fold_rate, all_in_rate, wtsd, tempo_norm),
        }

    group_profiles = {}
    for grp, ids in grouped.items():
        agg_st = {
            'hands': 0, 'vpip_hands': 0, 'pfr_hands': 0, 'show_hands': 0,
            'agg': 0, 'folds': 0, 'passive': 0, 'all_ins': 0,
            'decision_secs': [], 'co_groups': set(),
        }
        for pid in ids:
            if pid in stats:
                for k in ('hands', 'vpip_hands', 'pfr_hands', 'show_hands', 'agg', 'folds', 'passive', 'all_ins'):
                    agg_st[k] += stats[pid][k]
                agg_st['decision_secs'].extend(stats[pid]['decision_secs'])
                agg_st['co_groups'].update(stats[pid]['co_groups'])
        if agg_st['hands'] > 0:
            group_profiles[grp] = {
                'metrics': _metrics(agg_st),
                'co_groups': agg_st['co_groups'],
                'hands': agg_st['hands'],
            }

    suggestions = {}
    max_dist = math.sqrt(7.0)
    for pid, info in audit['unmapped'].items():
        st = stats.get(pid)
        if not st or st['hands'] == 0:
            continue
        pm = _metrics(st)
        p_vec = pm['_vec']
        p_co = st['co_groups']
        p_games = pid_games.get(pid, {})

        excluded = set()
        for grp, ids in grouped.items():
            for g_pid in ids:
                for fname in set(p_games) & set(pid_games.get(g_pid, {})):
                    a0, a1 = p_games[fname]
                    b0, b1 = pid_games[g_pid][fname]
                    if a0 <= b1 and b0 <= a1:
                        excluded.add(grp)
                        break

        candidates = []
        for grp, gp in group_profiles.items():
            if grp in excluded:
                continue
            dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(p_vec, gp['metrics']['_vec'])))
            style_sim = max(0.0, 1.0 - (dist / (max_dist * 0.5)))
            union_co = p_co | gp['co_groups']
            co_sim = (len(p_co & gp['co_groups']) / len(union_co)) if union_co else 0.0
            score = round(0.65 * style_sim + 0.35 * co_sim, 3)
            candidates.append({
                'group': grp,
                'score': score,
                'style_sim': round(style_sim, 3),
                'coplayer_sim': round(co_sim, 3),
            })
        candidates.sort(key=lambda x: x['score'], reverse=True)
        suggestions[pid] = {
            'names': info['names'],
            'hands': st['hands'],
            'low_sample': st['hands'] < min_hands,
            'metrics': {k: v for k, v in pm.items() if k != '_vec'},
            'excluded_groups': sorted(excluded),
            'top_candidates': candidates[:3],
        }

    return suggestions
