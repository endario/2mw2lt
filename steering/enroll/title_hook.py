#!/usr/bin/env python3
"""Keep a connected Claude session's own title behind its short id."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import python_floor
python_floor.hook(blocking=False)  # SessionStart and UserPromptSubmit must not block the session

import hashlib
import json
import re

from atomic_file import write_atomic
from connect import minted_name, project_dir, records
from local_workspace import required_workspace_root

PREFIX = re.compile(r'^(?:\[[0-9a-fA-F]{8}\] )+')


def title(current: str, previous: dict, generated: str, short_id: str) -> tuple[str, bool]:
    manual = bool(current and current != previous.get('last')) or bool(previous.get('manual'))
    if current and current != previous.get('last'):
        base = current
    elif manual:
        base = previous.get('base', '')
    else:
        base = generated
    base = PREFIX.sub('', base)
    return (f'[{short_id}] {base}' if base else '', manual)


def generated_title(path: str) -> str:
    result = ''
    try:
        with open(path, encoding='utf-8') as transcript:
            for line in transcript:
                if 'ai-title' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get('type') == 'ai-title' and isinstance(entry.get('aiTitle'), str):
                    result = entry['aiTitle'] or result
    except OSError:
        pass
    return result


def main(payload: dict) -> dict:
    if payload.get('hook_event_name') == 'SessionStart' and payload.get('source') not in ('startup', 'resume', 'fork'):
        return {}
    provider_id = payload.get('session_id')
    if not isinstance(provider_id, str) or not provider_id:
        return {}
    ws = required_workspace_root(project_dir(), timeout=2.0)  # bound: leave time inside the five-second hook budget
    session = minted_name(records(ws), provider_id)
    if not session:
        return {}
    short_id = session.rsplit('-', 1)[-1]
    if not re.fullmatch(r'[0-9a-fA-F]{8}', short_id):
        short_id = provider_id[:8]
        if not re.fullmatch(r'[0-9a-fA-F]{8}', short_id):
            return {}
    path = ws / '.claude' / 'steering-titles' / hashlib.sha256(provider_id.encode()).hexdigest()
    try:
        previous = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(previous, dict):
            previous = {}
    except (OSError, ValueError):
        previous = {}
    current = payload.get('session_title')
    current = current if isinstance(current, str) else ''
    transcript = payload.get('transcript_path')
    result, manual = title(current, previous, generated_title(transcript) if isinstance(transcript, str) else '', short_id)
    if not result or result == current:
        return {}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path.parent / '.gitignore', '*\n')
    write_atomic(path, json.dumps({'last': result, 'manual': manual, 'base': PREFIX.sub('', result)}))
    return {'hookSpecificOutput': {'hookEventName': payload['hook_event_name'], 'sessionTitle': result}}


if __name__ == '__main__':
    try:
        payload = json.load(sys.stdin)
        print(json.dumps(main(payload) if isinstance(payload, dict) else {}))
    except SystemExit as error:
        if 'not a workspace' not in str(error):
            print('2mw2lt title hook: workspace lookup failed', file=sys.stderr)
        print('{}')
    except Exception as error:
        print(f'2mw2lt title hook: {type(error).__name__}', file=sys.stderr)
        print('{}')
