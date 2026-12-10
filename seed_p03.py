"""Seed data/compile_cache.json with the Night 0 (P-03) translations published in Rule Language §1.7."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import compiler
from tests.test_night import R1, R3, ATO02, ATO03
R2_ATO02 = ("Decline it as an account takeover and freeze the account when three things come together: the customer's "
            "latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, "
            "and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a "
            "transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, "
            "don't check any further rules.")
for t, c in ((R1, ATO02), (R3, ATO03), (R2_ATO02, ATO02)):
    compiler.seed(t, c)
compiler._save_cache()
print("seeded", compiler.CACHE_PATH)
