"""Append-only schema migrations.

Each version is applied once, in order, inside its own transaction.
Existing versions are never edited after release: a schema change is a
new version appended here, so a database created by any earlier build
upgrades by replaying only the versions it has not seen.

Conventions shared by every table: timestamps are ISO-8601 UTC text,
dates are ISO calendar dates, booleans are 0/1 integers, and short
lists (such as eligibility reason codes) are JSON text. Money, where a
later area needs it, is integer USD cents.

The version tuples live in range modules of six versions each,
built from the shared builders in ``builders``; this package
assembles them in version order. Splitting the old single
module changed no DDL: the assembled ``MIGRATIONS`` tuple is
byte-identical to the pre-split one (hash-checked at split time).
"""

from __future__ import annotations

from veinline.migrations.v01_06 import PART as _PART_1
from veinline.migrations.v07_12 import PART as _PART_2
from veinline.migrations.v13_18 import PART as _PART_3
from veinline.migrations.v19_24 import PART as _PART_4
from veinline.migrations.v25_30 import PART as _PART_5
from veinline.migrations.v31_36 import PART as _PART_6
from veinline.migrations.v37_42 import PART as _PART_7
from veinline.migrations.v43_48 import PART as _PART_8
from veinline.migrations.v49_54 import PART as _PART_9
from veinline.migrations.v55_60 import PART as _PART_10
from veinline.migrations.v61_66 import PART as _PART_11
from veinline.migrations.v67_72 import PART as _PART_12
from veinline.migrations.v73_78 import PART as _PART_13

MIGRATIONS: tuple[tuple[int, str], ...] = (
    _PART_1 + _PART_2 + _PART_3 + _PART_4 + _PART_5 + _PART_6
     + _PART_7 + _PART_8 + _PART_9 + _PART_10 + _PART_11 + _PART_12
    + _PART_13)

__all__ = ["MIGRATIONS"]
