"""Read the user's existing MiniMax entry without exporting or printing credentials."""
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class MiniMaxConfig:
    base_url: str
    model: str
    source: str
    api_key: str = field(repr=False)


def existing_minimax():
    key = os.environ.get('MINIMAX_API_KEY')
    if key:
        cfg = MiniMaxConfig(os.environ.get('MINIMAX_BASE_URL', 'https://api.minimaxi.com/v1'),
                            os.environ.get('MINIMAX_MODEL', 'MiniMax-M2.7'), 'environment', key)
    else:
        path = Path.home() / '.cc-switch' / 'cc-switch.db'
        with sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True) as connection:
            rows = connection.execute(
                "SELECT settings_config FROM providers WHERE name = 'MiniMax' AND app_type = 'claude'"
            ).fetchall()
        if len(rows) != 1:
            raise ValueError('Expected exactly one existing MiniMax provider')
        env = json.loads(rows[0][0])['env']
        original = env['ANTHROPIC_BASE_URL'].rstrip('/')
        base = original.removesuffix('/anthropic') + '/v1'
        cfg = MiniMaxConfig(base, env['ANTHROPIC_MODEL'], 'CC Switch read-only provider',
                            env['ANTHROPIC_AUTH_TOKEN'])
    if urlparse(cfg.base_url).hostname not in {'api.minimaxi.com', 'api.minimax.io'}:
        raise ValueError('Refusing to send MiniMax credential outside the official configured service')
    if not cfg.api_key or not cfg.model:
        raise ValueError('MiniMax credential or model absent')
    return cfg
