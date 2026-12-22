import json
import os
from poker.classes.poker import Poker


def load_grouped(path: str = None) -> dict:
    """Load canonical player-to-ID mappings from JSON as {name: tuple(ids)}."""
    if path is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'player_groups.json')
    with open(path, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    return {name: tuple(ids) for name, ids in raw.items()}


if __name__ == '__main__':
    me = 'Peter @ Jf-Q4OmfIt'
    repo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data-lake', '01_Bronze', 'poker')
    grouped = load_grouped()
    user_inputs = {'me': me, 'repo': repo, 'grouped': grouped, 'line_limit': 50, 'item_limit': 50}
    p = Poker(user_inputs=user_inputs)
