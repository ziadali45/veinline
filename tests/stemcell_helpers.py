"""Factories for cord blood / stem cell registry tests."""

from __future__ import annotations

from veinline.stemcell import HlaTyping

# The recipient most search tests type against; a unit built with the
# same alleles is an exact 6/6 match for them.
RECIPIENT_HLA = HlaTyping(a=("A*02:01", "A*03:01"), b=("B*07:02", "B*44:02"),
                          dr=("DRB1*04:01", "DRB1*15:01"))
