"""
Functions used in the parsing of Poker Now logs.
"""
# pylint: disable=E0401
# pylint: disable=E0611
import os
import re
import csv
import datetime
from poker.classes.hand import Hand


def group_names(d: dict = None) -> dict:
    group_dict = {'other': ''}
    if d:
        for key, values in d.items():
            for value in values:
                group_dict[value] = key
    return group_dict


def get_player_id(s: str) -> str:
    if s:
        return s.split('@')[1].strip()
    else:
        return None


def get_player_name(s: str) -> str:
    if s:
        return s.split('@')[0].strip()
    else:
        return None


def player_id_name(s: str):
    s = s.split('"')[1]
    return s, get_player_id(s), get_player_name(s)


def read_csv(folder: str, file_name: str) -> list:
    """Read a Poker Now CSV log, stripping any UTF-8 BOM with latin1 fallback."""
    file_path = os.path.join(folder, file_name)
    for encoding in ('utf-8-sig', 'latin1'):
        try:
            with open(file_path, 'r', encoding=encoding) as f:
                return list(csv.DictReader(f, delimiter=','))
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError('utf-8-sig', b'', 0, 1, f'Unable to decode {file_path}')


def rename_logs(path: str, dry_run: bool = False) -> list:
    """Rename Poker Now CSV log files to a standard ``YYYY_MM_DD_Poker Log`` format.

    The game date is determined by reading the earliest ``at`` timestamp found
    inside each CSV.  Files that already match the target naming scheme are
    skipped.  When more than one file maps to the same calendar date the first
    file keeps the plain name and each subsequent collision receives a numeric
    suffix (``_02``, ``_03``, …).

    Parameters
    ----------
    path : str
        Path to a folder containing Poker Now CSV log files.
    dry_run : bool, optional
        When ``True`` the function prints what would be renamed without
        actually writing anything to disk.  Useful for previewing changes
        before committing.  Defaults to ``False``.

    Returns
    -------
    list of dict
        One entry per file that was (or would be) renamed, each with the
        keys ``'old'`` and ``'new'`` containing the original and target
        file names respectively.
    """
    target_pattern = re.compile(r'^\d{4}_\d{2}_\d{2}_Poker Log(_\d{2})?\.csv$')

    files = [f for f in os.listdir(path) if f.endswith('.csv')]

    # --- pass 1: resolve the game date for every file that needs renaming ---
    pending = []   # list of (old_name, date_obj)
    for file in files:
        if target_pattern.match(file):
            continue  # already correctly named — skip

        rows = read_csv(path, file)
        if not rows:
            continue

        # Find the earliest timestamp in the file to get the true game date
        dates = []
        for row in rows:
            at_raw = row.get('at', '')
            if at_raw:
                try:
                    dt = datetime.datetime.strptime(at_raw.split('.')[0], '%Y-%m-%dT%H:%M:%S')
                    dates.append(dt.date())
                except ValueError:
                    pass

        if not dates:
            continue

        game_date = min(dates)
        pending.append((file, game_date))

    # --- pass 2: sort by (date, original name) for deterministic ordering ---
    pending.sort(key=lambda x: (x[1], x[0]))

    # Count how many files already exist for each date (from already-renamed files)
    date_counts: dict = {}
    for existing in files:
        m = target_pattern.match(existing)
        if m:
            try:
                d = datetime.date(int(existing[:4]), int(existing[5:7]), int(existing[8:10]))
                date_counts[d] = date_counts.get(d, 0) + 1
            except ValueError:
                pass

    # --- pass 3: assign new names and rename ---
    renames = []
    for old_name, game_date in pending:
        count = date_counts.get(game_date, 0)

        if count == 0:
            new_name = game_date.strftime('%Y_%m_%d') + '_Poker Log.csv'
        else:
            new_name = game_date.strftime('%Y_%m_%d') + f'_Poker Log_{count + 1:02d}.csv'

        date_counts[game_date] = count + 1
        renames.append({'old': old_name, 'new': new_name})

        if dry_run:
            print(f'[dry-run] {old_name!r}  ->  {new_name!r}')
        else:
            src = os.path.join(path, old_name)
            dst = os.path.join(path, new_name)
            os.rename(src, dst)
            print(f'Renamed: {old_name!r}  ->  {new_name!r}')

    return renames


def find_duplicates(path: str, dry_run: bool = True, delete: bool = False) -> dict:
    """Find duplicate CSV files by content hash, regardless of filename.

    Walks the entire directory tree rooted at ``path``, hashes every ``.csv``
    file with SHA-256, and groups files that share the same hash.  Files with
    a unique hash are never reported.

    Parameters
    ----------
    path : str
        Root directory to scan.  All subdirectories are included recursively.
    dry_run : bool, optional
        When ``True`` (default) prints a duplicate report without touching the
        filesystem.  Set to ``False`` together with ``delete=True`` to actually
        remove duplicates.
    delete : bool, optional
        When ``True`` **and** ``dry_run=False``, deletes all but the first file
        in each duplicate group.  The "keeper" is chosen by sorting the full
        paths alphabetically — the lexicographically smallest path is kept so
        that root-level files are preferred over those in subdirectories.
        Defaults to ``False``.

    Returns
    -------
    dict
        Mapping of ``sha256_hex -> [list of absolute file paths]`` for every
        group that contains more than one file.  Single-file groups are
        excluded.

    Examples
    --------
    >>> # Preview duplicates without changing anything
    >>> dupes = find_duplicates(r'../data-lake/01_Bronze/poker', dry_run=True)

    >>> # Delete duplicates (keeps root-level / lexicographically first file)
    >>> dupes = find_duplicates(r'../data-lake/01_Bronze/poker', dry_run=False, delete=True)
    """
    import hashlib

    def _hash_file(filepath: str, chunk: int = 65536) -> str:
        h = hashlib.sha256()
        with open(filepath, 'rb') as f:
            while block := f.read(chunk):
                h.update(block)
        return h.hexdigest()

    # Walk the full directory tree and hash every CSV
    hash_map: dict[str, list[str]] = {}
    for dirpath, _, filenames in os.walk(path):
        for fname in filenames:
            if not fname.lower().endswith('.csv'):
                continue
            full = os.path.abspath(os.path.join(dirpath, fname))
            digest = _hash_file(full)
            hash_map.setdefault(digest, []).append(full)

    # Keep only groups with more than one file
    duplicates = {h: sorted(paths) for h, paths in hash_map.items() if len(paths) > 1}

    if not duplicates:
        print('No duplicate files found.')
        return duplicates

    total_dupes = sum(len(v) - 1 for v in duplicates.values())
    label = '[dry-run] ' if dry_run else ''
    print(f'{label}Found {len(duplicates)} duplicate group(s) — {total_dupes} redundant file(s):\n')

    for i, (digest, paths) in enumerate(duplicates.items(), 1):
        keeper = paths[0]
        redundant = paths[1:]
        print(f'  Group {i}  [{digest[:12]}...]')
        print(f'    KEEP : {keeper}')
        for p in redundant:
            if dry_run or not delete:
                print(f'    DUPE : {p}')
            else:
                os.remove(p)
                print(f'    DELETED : {p}')
        print()

    if dry_run:
        print(f'Dry-run complete.  Pass dry_run=False, delete=True to remove duplicates.')
    elif delete:
        print(f'Deleted {total_dupes} redundant file(s).')

    return duplicates


def _load_game_overrides() -> dict:
    """Load per-game parser overrides (e.g., start_hand) from poker/game_overrides.json."""
    import json
    overrides_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        'game_overrides.json',
    )
    if not os.path.exists(overrides_path):
        return {}
    with open(overrides_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def parser(repo: str, file_name: str, me: str, player_dct: dict = None):

    overrides = _load_game_overrides().get(file_name, {})
    start_hand = overrides.get('start_hand', 1)
    start_prefix = f'-- starting hand #{start_hand}'
    lst, keep, player_names, hand_cnt, start_end, chips, player_dct, raw = [], False, set(), start_hand, {}, {}, group_names(player_dct), read_csv(repo, file_name)[::-1]
    seated = {}
    stood_pids = set()
    extra_rows = []
    for i in raw:
        i['game_id'] = file_name
        i['at'] = datetime.datetime.strptime(i['at'].split('.')[0].replace('T', ' '), '%Y-%m-%d %H:%M:%S')
        i['entry'] = i['entry'].strip()\
            .replace("♣", " Clubs")\
            .replace("♦", " Diamonds")\
            .replace("♥", " Hearts")\
            .replace("♠", " Spades")\
            .replace("â£", " Clubs")\
            .replace("â¦", " Diamonds")\
            .replace("â¥", " Hearts")\
            .replace("â", " Spades")\
            .replace('1 Clubs', 'A Clubs')\
            .replace('1 Diamonds', 'A Diamonds')\
            .replace('1 Hearts', 'A Hearts')\
            .replace('1 Spades', 'A Spades')
        if i.get('oder'):
            del i['order']

        if not keep:
            if i['entry'].startswith(start_prefix):
                start_end[hand_cnt] = {'startTs': i['at'], 'endTs': None}
                keep = True
            else:
                continue
        else:
            if i['entry'].startswith('-- starting hand #'):
                hand_cnt = int(i['entry'].replace('-- starting hand #', '').split('(')[0].strip())
                start_end[hand_cnt] = {'startTs': i['at'], 'endTs': None}
                chips = {}
            elif i['entry'].startswith('-- ending hand #'):
                start_end[hand_cnt]['endTs'] = i['at']
            elif i['entry'].startswith('Player stacks:'):
                s = i['entry'].replace('Player stacks: ', '').split(' | ')
                for j in s:
                    j = j.split('"')
                    if j[1] not in player_names:
                        player_names.add(j[1])
                    chips[j[1]] = float(j[2].replace(' (', '').replace(')', ''))
                i['move'], i['value'] = 'Player Stacks', 0.0
            i['hand'] = {'number': hand_cnt}
            i['starting_chips'] = dict(chips)
            if not i['entry'].startswith('-- starting hand #')\
                    and not i['entry'].startswith('-- ending hand #')\
                    and i['entry'] not in ('Dead Small Blind', 'Dead Big Blind'):
                lst.append(i)

    # Hand Related
    hand_dct, hand_lst = {'win_cards': [], 'event_lst': [], 'event_dct': {}}, []

    # Event Related
    prev_dct = {'hand_cnt': start_hand,
                'pot': 0.0,
                'starting_chips': {},
                'current_chips': {},
                'time': lst[0]['at'],
                'player': None,
                'amount': None,
                'position': 'Pre Flop',
                'event': None,
                'winner': {'players': []},
                'table_cards': {'winner': []},
                'joined': [],
                'remaining_players': [],
                'street_bet': {}}

    for i in lst:
        i['hand'] = {**i['hand'], **start_end[i['hand']['number']]}
        if i.get('hand') and i['hand']['number'] != prev_dct['hand_cnt']:
            # Save old information
            hand_dct['game_id'] = prev_dct['event']['game_id']
            hand_dct['start_time'] = prev_dct['event']['hand_startTs']
            hand_dct['end_time'] = prev_dct['event']['hand_endTs']
            hand_dct['hand_time'] = hand_dct['end_time'] - hand_dct['start_time']
            hand_dct['hand_number'] = prev_dct['hand_cnt']
            hand_dct['starting_chips'] = dict(prev_dct['starting_chips'])
            hand_dct['ending_chips'] = dict(prev_dct['current_chips'])
            hand_dct['total_chips'] = sum(list(hand_dct['ending_chips'].values()))
            hand_dct['position'] = prev_dct['position']
            hand_dct['all_cards'] = list(set(sum(list(prev_dct['table_cards'].values()), [])))
            hand_dct['table_cards'] = prev_dct['table_cards']
            hand_dct['pot_size'] = prev_dct['pot']
            hand_dct['joined'] = prev_dct['joined']
            hand_dct['winner'] = prev_dct['winner']['players']
            hand_dct['win_stack'] = prev_dct['winner']['value']
            hand_dct['win_hand'] = prev_dct['winner'].get('with')
            hand_dct['win_cards'] = prev_dct['table_cards']['winner']
            hand_dct['ending_players'] = prev_dct['remaining_players']
            for j in prev_dct['winner']['players']:
                if j in prev_dct['table_cards']:
                    hand_dct['win_cards'].extend(prev_dct['table_cards'][j])
            hand_dct['win_cards'] = list(set(hand_dct['win_cards']))
            hand_lst.append(Hand(hand_dct))
            hand_dct = {'win_cards': [], 'event_lst': [], 'event_dct': {}}

            # Reset prev_dct
            prev_dct = {'hand_cnt': i['hand']['number'],
                        'pot': 0.0,
                        'starting_chips': dict(i['starting_chips']),
                        'current_chips': dict(i['starting_chips']),
                        'time': i['at'],
                        'player': None,
                        'amount': None,
                        'position': 'Pre Flop',
                        'event': None,
                        'winner': {'players': []},
                        'table_cards': {'winner': []},
                        'joined': [],
                        'remaining_players': [],
                        'street_bet': {}}

        if i['entry'].endswith(' and go all in'):
            i['allIn'] = True

        if ' calls ' in i['entry']:
            i['move'], i['value'] = 'Call', i['entry'].split(' calls ')[1]
            if i.get('allIn', False):
                i['value'] = i['value'].replace(' and go all in', '')
            i['value'] = float(i['value'])
        elif i['entry'].endswith('checks'):
            i['move'] = 'Checks'
        elif i['entry'].endswith('folds'):
            i['move'] = 'Fold'
        elif ' bets ' in i['entry']:
            i['move'], i['value'] = 'Bet', i['entry'].split(' bets ')[1]
            if i.get('allIn', False):
                i['value'] = i['value'].replace(' and go all in', '')
            i['value'] = float(i['value'])
        elif ' shows ' in i['entry']:
            i['move'], i['cards'] = 'Show', i['entry'].split(' shows a ')[1].replace('.', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['player'], prev_dct['amount'], prev_dct['table_cards'][i['entry'].split('"')[1]] = None, None, i['cards']
        elif ' collected ' in i['entry']:
            i['move'], i['value'] = 'Win', float(i['entry'].split(' collected ')[1].split(' from ')[0])
            if i['entry'].endswith(')'):
                i['winWith'] = i['entry'].split(' pot with ')[1].replace(' (combination: ', ', [').replace(')', ']')
                i['cards'] = i['winWith'].split('[')[1].replace(']', '').split(',')
                i['cards'] = [j.strip() for j in i['cards']]
                prev_dct['winner']['with'] = i['winWith'].split(', [')[0]
                prev_dct['table_cards']['winner'] = i['cards']
            prev_dct['winner']['players'].append(i['entry'].split('"')[1])
            prev_dct['winner']['value'] = i['value']
            win_player = i['entry'].split('"')[1]
            if win_player in prev_dct['current_chips']:
                prev_dct['current_chips'][win_player] += i['value']
        elif i['entry'].startswith('Player stacks: '):
            prev_dct['starting_chips'] = dict(i['starting_chips'])
            prev_dct['remaining_players'] = list(prev_dct['starting_chips'].keys())
            for p_label, stack_val in prev_dct['starting_chips'].items():
                pid = get_player_id(p_label)
                if pid and not seated.get(pid) and pid in stood_pids:
                    seated[pid] = p_label
                    stood_pids.discard(pid)
                    extra_rows.append({
                        'game_id': file_name,
                        'at': i['at'],
                        'entry': f'Implicit join from player stacks for "{p_label}"',
                        'move': 'Joined',
                        'value': stack_val,
                        'player': p_label,
                        'playerId': pid,
                        'playerName': get_player_name(p_label),
                        'playerGroup': player_dct.get(pid, 'other'),
                    })
        elif ' big blind of ' in i['entry']:
            i['move'], i['value'] = 'Big Blind', i['entry'].split(' big blind of ')[1]
            if i.get('allIn', False):
                i['value'] = i['value'].replace(' and go all in', '')
            i['value'] = float(i['value'])
        elif ' raises to ' in i['entry']:
            i['move'], i['value'] = 'Raise', i['entry'].split(' raises to ')[1]
            if i.get('allIn', False):
                i['value'] = i['value'].replace(' and go all in', '')
            i['value'] = float(i['value'])
        elif ' small blind of ' in i['entry']:
            i['move'], i['value'] = 'Small Blind', i['entry'].split(' small blind of ')[1]
            if i.get('allIn', False):
                i['value'] = i['value'].replace(' and go all in', '')
            i['value'] = float(i['value'])
        elif i['entry'].startswith('Your hand is'):
            i['player'], i['move'], i['cards'] = me, 'Your Hand', i['entry'].replace('Your hand is ', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['table_cards']['your_cards'] = i['cards']
        elif i['entry'].startswith('Flop') or i['entry'].startswith('flop'):
            i['move'], i['cards'] = 'Flop', i['entry'].split('[')[1].replace(']', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['player'], prev_dct['amount'], prev_dct['position'], prev_dct['table_cards']['flop'] = None, None, 'Post Flop', i['cards']
            prev_dct['street_bet'] = {}
        elif i['entry'].startswith('Turn') or i['entry'].startswith('turn'):
            i['move'], i['cards'] = 'Turn', i['entry'].split('[')[1].replace(']', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['player'], prev_dct['amount'], prev_dct['position'], prev_dct['table_cards']['turn'] = None, None, 'Post Turn', i['cards']
            prev_dct['street_bet'] = {}
        elif i['entry'].startswith('River') or i['entry'].startswith('river'):
            i['move'], i['cards'] = 'River', i['entry'].split('[')[1].replace(']', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['player'], prev_dct['amount'], prev_dct['position'], prev_dct['table_cards']['river'] = None, None, 'Post River', i['cards']
            prev_dct['street_bet'] = {}
        elif i['entry'].startswith('Undealt cards') or i['entry'].startswith('undealt cards'):
            i['move'], i['cards'] = 'Undealt Cards', i['entry'].split('[')[1].replace(']', '').split(',')
            i['cards'] = [j.strip() for j in i['cards']]
            prev_dct['player'], prev_dct['amount'], prev_dct['table_cards']['undealt'] = None, None, i['cards']
        elif i['entry'].startswith('Uncalled bet '):
            i['move'], i['value'] = 'Uncalled Bet', float(i['entry'].replace('Uncalled bet of ', '').split(' returned to')[0])
            uncalled_player = i['entry'].split('"')[1]
            if uncalled_player in prev_dct['current_chips']:
                prev_dct['current_chips'][uncalled_player] += i['value']
            prev_dct['player'], prev_dct['amount'] = None, None
        elif ' joined the game with ' in i['entry']:
            _, pid, _ = player_id_name(i['entry'])
            i['value'] = float(i['entry'].split('with a stack of ')[1].replace('.', ''))
            if seated.get(pid):
                i['move'] = 'Joined (Duplicate)'
            else:
                i['move'] = 'Joined'
                seated[pid] = i['entry'].split('"')[1]
                stood_pids.discard(pid)
                prev_dct['joined'].append(i['entry'].split('"')[1])
        elif i['entry'].endswith('requested a seat.'):
            i['move'] = 'Request'
        elif i['entry'].startswith('The admin approved the '):
            i['move'] = 'Approved'
            i['value'] = float(i['entry'].split('with a stack of ')[1].replace('.', ''))
        elif 'stand up with ' in i['entry']:
            _, pid, _ = player_id_name(i['entry'])
            i['value'] = float(i['entry'].split('with the stack of ')[1].replace('.', ''))
            if seated.get(pid):
                i['move'] = 'Stands'
                seated[pid] = None
                stood_pids.add(pid)
            else:
                i['move'] = 'Stands (Unseated)'
        elif ' sit back with ' in i['entry']:
            i['move'] = 'Sits'
            i['value'] = float(i['entry'].split('with the stack of ')[1].replace('.', ''))
        elif ' quits the game with ' in i['entry']:
            _, pid, _ = player_id_name(i['entry'])
            i['value'] = float(i['entry'].split('with a stack of ')[1].replace('.', ''))
            if seated.get(pid):
                i['move'] = 'Quits'
                seated[pid] = None
            else:
                i['move'] = 'Quits (Unseated)'
        elif i['entry'].startswith('The admin updated the player '):
            m = re.search(r'"([^"]+)" stack from (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?)', i['entry'])
            if m:
                pid = get_player_id(m.group(1))
                if seated.get(pid):
                    i['move'] = 'Admin Update'
                    i['value'] = float(m.group(3)) - float(m.group(2))
                else:
                    i['move'] = 'Game'
            else:
                i['move'] = 'Game'
        elif i['entry'].startswith('The game')\
                or 'run it twice' in i['entry']\
                or i['entry'].startswith('WARNING:')\
                or i['entry'].startswith('The admin ')\
                or i['entry'].startswith('Remaining players ')\
                or i['entry'].endswith('canceled the seat request.')\
                or ' passed the room ownership ' in i['entry']:
            i['move'] = 'Game'

        if i.get('move') and i['move'] not in ('Player Stacks', 'Your Hand', 'Flop', 'Turn', 'River', 'Game', 'Undealt Cards'):
            i['player'], i['playerId'], i['playerName'] = player_id_name(i['entry'])
            i['playerGroup'] = player_dct.get(i['playerId'], 'other')

            if i['move'] in ('Bet', 'Raise', 'Small Blind', 'Big Blind'):
                if i['move'] in ('Raise', 'Big Blind'):
                    i['actionFrom'], i['actionAmount'] = prev_dct['player'], prev_dct['amount']
                prev_dct['player'], prev_dct['amount'] = i['player'], i['value']
            elif prev_dct['player']:
                i['actionFrom'], i['actionAmount'] = prev_dct['player'], prev_dct['amount']

            if i.get('move') not in ('Win', 'Uncalled Bet', 'Joined', 'Joined (Duplicate)', 'Request', 'Approved', 'Stands', 'Stands (Unseated)', 'Sits', 'Quits', 'Quits (Unseated)', 'Admin Update'):
                val = i.get('value', 0.0)
                if i.get('move') == 'Raise':
                    already = prev_dct['street_bet'].get(i['player'], 0.0)
                    delta = max(0.0, val - already)
                    prev_dct['street_bet'][i['player']] = val
                elif i.get('move') in ('Bet', 'Call', 'Small Blind', 'Big Blind'):
                    delta = val
                    prev_dct['street_bet'][i['player']] = prev_dct['street_bet'].get(i['player'], 0.0) + delta
                else:
                    delta = val
                prev_dct['pot'] += delta
                if i.get('player') in prev_dct['current_chips']:
                    prev_dct['current_chips'][i['player']] -= delta
            if i.get('move') in ('Fold', 'Quits', 'Stands'):
                if i['player'] in prev_dct['remaining_players']:
                    prev_dct['remaining_players'].remove(i['player'])
        i['current_chips'] = dict(prev_dct['current_chips'])
        i['pot'] = prev_dct['pot']
        i['decisionTime'] = prev_dct['time']
        i['position'] = prev_dct['position']
        i['remaining_players'] = prev_dct['remaining_players'].copy()
        prev_dct['time'] = i['at']
        prev_dct['starting_chips'] = dict(i['starting_chips']) if i['starting_chips'] != prev_dct['starting_chips'] else prev_dct['starting_chips']
        for j in ('starting_chips', 'current_chips', 'hand'):
            if j in i:
                if i[j]:
                    for key, value in i[j].items():
                        i[f"{j}_{key}"] = value
                del i[j]
        hand_dct['event_lst'].append(i)
        if i.get('move'):
            if not hand_dct['event_dct'].get(i['move']):
                hand_dct['event_dct'][i['move']] = [i]
            else:
                hand_dct['event_dct'][i['move']].append(i)
            prev_dct['event'] = i

    # Append implicit joins and cash out any players still seated when the game ended
    lst.extend(extra_rows)
    for pid, p_label in seated.items():
        if p_label and p_label in prev_dct['current_chips']:
            lst.append({
                'game_id': file_name,
                'at': prev_dct['time'],
                'entry': f'End of game cashout for "{p_label}"',
                'move': 'End Cashout',
                'value': prev_dct['current_chips'][p_label],
                'player': p_label,
                'playerId': pid,
                'playerName': get_player_name(p_label),
                'playerGroup': player_dct.get(pid, 'other'),
            })
    return lst, hand_lst


def parse_games(repo: str, user_name: str, grouped: dict = None):
    """This function grabs files within a given repo and parses the log file."""
    if not os.path.exists(repo):
        raise FileNotFoundError(f"The directory '{repo}' does not exist.")
    
    lst, hands = [], []
    files = [f for f in os.listdir(repo) if os.path.isfile(os.path.join(repo, f))]
    for file in files:
        if file.endswith('.csv'):
            event_lst, hand_lst = parser(repo, file, user_name, grouped)
            lst.extend(event_lst)
            hands.extend(hand_lst)
    return lst, hands


from poker.utils.identity import get_player_lookup, audit_player_groups, suggest_player_groups  # noqa: E402, F401
