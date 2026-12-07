"""Layer 3: one plain sentence, 2–3 reasons and one suggested action for an HSE manager.

The language model only ever sees derived, de-identified phrases ("sleep shorter than usual for 3 nights",
"62 hours worked in the last 7 days", "assigned to confined space today") and the priority. Never a name,
badge, site, participant code, date or reading. Its answer must match a fixed JSON shape and pass a wording
check (no medical words, known action); anything else, a missing API key, a missing `anthropic` package or
any error falls back to the template text, so the page never depends on the model.

Enable it with `pip install anthropic` and `ANTHROPIC_API_KEY` (or an `ant auth login` profile) and
`SENTRA_HSE_LLM=1`. Answers are cached per set of phrases in the HSE store.
"""
import hashlib
import json
import os
import re

from .rules import ACTIONS
from .wellbeing import RULES

BANNED = re.compile(r'diagnos|disease|illness|\bill\b|condition|symptom|medical|clinical|disorder|heart|cardiac|'
                    r'\bhrv\b|\bbpm\b|blood|apnea|apnoea|insomnia|depress|anxiety|disorder|patholog|treat',
                    re.IGNORECASE)
SYSTEM = (
    "You write short notes for a construction site's HSE (health, safety and environment) manager, who is not "
    "medically trained. You receive de-identified observations about one worker. Write: one plain sentence "
    "saying why this worker needs attention today, 2 or 3 short reasons, and one suggested action chosen from "
    "the allowed list. Rules: refer to the worker only as {name}. Use everyday words like 'sleeping less than "
    "usual' or 'recovery lower than their normal'. Never mention medical terms, conditions, diagnoses, heart "
    "rate or body measurements, and never guess causes. Do not invent facts beyond the observations. This is a "
    "wellbeing and fitness-for-shift prompt, not a medical assessment.")
SCHEMA = {
    'type': 'object',
    'properties': {
        'sentence': {'type': 'string'},
        'reasons': {'type': 'array', 'items': {'type': 'string'}},
        'action': {'type': 'string', 'enum': list(ACTIONS)},
        'action_detail': {'type': 'string'},
    },
    'required': ['sentence', 'reasons', 'action', 'action_detail'],
    'additionalProperties': False,
}
TEMPLATE_ACTION = {
    'decline_high_risk': 'pair_up', 'unfit_high_risk': 'reassign', 'expired_cert_high_risk': 'reassign',
    'expiring_cert_high_risk': 'renew_certificate', 'decline_long_hours': 'review_hours',
    'decline_after_incident': 'check_in', 'long_hours': 'review_hours', 'decline_only': 'check_in',
}
ACTION_DETAIL = {
    'check_in': 'Have a short, private check-in before the shift starts.',
    'pair_up': 'Pair them with an experienced colleague for today’s high-risk work.',
    'extra_break': 'Plan an extra rest break during the shift.',
    'reassign': 'Move them to lower-risk work today and review again tomorrow.',
    'renew_certificate': 'Book the certificate renewal before it lapses.',
    'review_hours': 'Review their rota and plan a rest day soon.',
}
LEADS = {
    'decline_high_risk': '{name} is below their normal and is on high-risk work today.',
    'unfit_high_risk': '{name} is on high-risk work today while not cleared as fully fit.',
    'expired_cert_high_risk': '{name} is on high-risk work today without a valid certificate for it.',
    'expiring_cert_high_risk': '{name}’s certificate for today’s high-risk work expires soon.',
    'decline_long_hours': '{name} has been below their normal for several days while working long hours.',
    'decline_after_incident': '{name} is below their normal shortly after being involved in an event on site.',
    'long_hours': '{name} has worked long hours recently and may need rest planned in.',
    'decline_only': '{name} has been below their normal for a few days.',
}


def _cap(text):
    return text[:1].upper() + text[1:] if text else text


def template(insight):
    """The fallback text for a combined insight (`rules.combine`)."""
    rule = insight['top_rule']
    action = TEMPLATE_ACTION[rule]
    if rule == 'decline_high_risk' and any(f['detail'].get('streak', 0) >= 3 for f in insight['factors']):
        action = 'reassign'
    return {'sentence': LEADS[rule], 'reasons': [_cap(p) for p in insight['features'][:3]], 'action': action,
            'action_detail': ACTION_DETAIL[action], 'source': 'template'}


def acceptable(answer):
    if not isinstance(answer, dict) or answer.get('action') not in ACTIONS:
        return False
    reasons = answer.get('reasons')
    if not isinstance(reasons, list) or not 2 <= len(reasons) <= 3 or not all(isinstance(r, str) and r for r in reasons):
        return False
    texts = [answer.get('sentence', ''), answer.get('action_detail', ''), *reasons]
    if any(not isinstance(t, str) or len(t) > 220 for t in texts) or '{name}' not in answer['sentence']:
        return False
    return not any(BANNED.search(t) for t in texts)


def cache_key(insight):
    return hashlib.sha256(json.dumps([insight['priority'], insight['features']]).encode()).hexdigest()


def ask_model(insight, cfg=None):
    """The model's answer (dict) or None. Imports the SDK lazily so it stays an optional dependency."""
    cfg = cfg or RULES['explain']
    try:
        import anthropic
    except ImportError:
        return None
    client = anthropic.Anthropic(timeout=cfg['timeout_seconds'], max_retries=1)
    observations = '\n'.join(f'- {p}' for p in insight['features'])
    response = client.messages.create(
        model=cfg['model'], max_tokens=cfg['max_tokens'], system=SYSTEM,
        output_config={'effort': cfg['effort'], 'format': {'type': 'json_schema', 'schema': SCHEMA}},
        messages=[{'role': 'user', 'content': f'Priority: {insight["priority"]}\nObservations:\n{observations}'}],
    )
    if response.stop_reason != 'end_turn':
        return None
    text = next((b.text for b in response.content if b.type == 'text'), None)
    return json.loads(text) if text else None


class Explainer:
    """Chooses the model or the template; `enabled` is off unless SENTRA_HSE_LLM=1."""

    def __init__(self, store=None, *, enabled=None, ask=ask_model):
        self.store, self.ask = store, ask
        self.enabled = os.environ.get('SENTRA_HSE_LLM') == '1' if enabled is None else enabled

    def __call__(self, insight):
        fallback = template(insight)
        if not self.enabled:
            return fallback
        key = cache_key(insight)
        if self.store is not None and (kept := self.store.explanation(key)):
            return kept
        try:
            answer = self.ask(insight)
        except Exception:
            answer = None
        if not acceptable(answer):
            return fallback
        answer = {**answer, 'source': 'model'}
        if self.store is not None:
            self.store.keep_explanation(key, answer)
        return answer
