# ADR-0002: Contract-First API

## Status

Accepted

## Decision

Version public HTTP contracts under `/api/v1`. Keep shared JSON schemas in `contracts/`; backend DTOs and frontend types are generated or checked from those contracts.

## Consequences

A contract change is a coordinated change. The frontend never reaches into backend persistence or invents endpoint paths.
