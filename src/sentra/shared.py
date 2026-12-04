"""Shared storage boundaries. All byte ceilings use decimal provider quotas."""
from dataclasses import dataclass
import hashlib
import re

from .datasets import canonical
from .errors import SentraError
from .local_store import CapacityStop,compact_record

# Supabase Pro included quotas (decimal bytes; the project moved from Free to Pro on November 18,
# 2026). Internal ceilings stay strictly below them, so the spend cap is never reached (#179).
PRO_INCLUDED = {'database_bytes': 8_000_000_000, 'object_bytes': 100_000_000_000,
                'monthly_egress_bytes': 250_000_000_000}
# Owner-approved internal ceilings, November 28, 2026 (#179).
MONTHLY_EGRESS_CEILING = 50_000_000_000


def plan_confirmed(section):
    """The operator confirmed the hosted plan. `confirmed_plan = "pro"` is current; the legacy
    `confirmed_free_plan = true` is still accepted so existing hosted secrets keep working."""
    return section.get('confirmed_plan') == 'pro' or section.get('confirmed_free_plan') is True


@dataclass(frozen=True)
class Limits:
    database_bytes: int = 6_000_000_000
    object_bytes: int = 20_000_000_000
    monthly_egress_bytes: int = MONTHLY_EGRESS_CEILING
    reserve_bytes: int = 200_000_000

    def __post_init__(self):
        for key in PRO_INCLUDED:
            value = getattr(self, key)
            if type(value) is not int or not 0 < value < PRO_INCLUDED[key]:
                raise SentraError('Hosted thresholds must be positive integers below the Supabase Pro included quotas.')
        if type(self.reserve_bytes) is not int or not 0 <= self.reserve_bytes < min(self.database_bytes, self.object_bytes):
            raise SentraError('Invalid hosted storage reserve.')

    def check(self, usage, *, database_add=0, object_add=0, egress_add=0):
        for key, maximum, addition, reserve in (
                ('database_bytes', self.database_bytes, database_add, self.reserve_bytes),
                ('object_bytes', self.object_bytes, object_add, self.reserve_bytes),
                ('egress_bytes', self.monthly_egress_bytes, egress_add, 0)):
            value = usage.get(key)
            if type(value) is not int or value < 0 or type(addition) is not int or addition < 0:
                raise CapacityStop('Hosted usage unavailable; stop and verify project/organization usage before resuming.')
            if value + addition + reserve >= maximum:
                raise CapacityStop('Hosted ' + key + ' threshold reached; existing data retained. Review usage and limits; no upgrade/deletion performed.')


def object_key(provider, participant, digest):
    if (provider not in ('google_health', 'whoop', 'fitbit_export')
            or not isinstance(participant, str) or not re.fullmatch(r'p[0-9]{2,4}', participant)
            or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)):
        raise SentraError('Invalid private object identity.')
    return f'{provider}/{participant}/{digest}.json.gz'


def signature(record):
    return hashlib.sha256(canonical(record).encode()).hexdigest()


def database_estimate(record):
    return len(canonical(compact_record(record)).encode())*10 + len(record['measurements'])*2048
