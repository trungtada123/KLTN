"""Finite input citation IDs at generation time; the old parser remains authoritative."""

from .constraint import VERSION, constrain_request, constraint_record

__all__ = ['VERSION', 'constrain_request', 'constraint_record']
