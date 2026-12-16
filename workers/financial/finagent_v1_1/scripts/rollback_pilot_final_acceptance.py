"""Restore V10 after verifying the exact final acceptance worker identity."""
from pilot_final_acceptance_bridge import execute

execute('rollback_pilot_input_repair_recheck', globals())
