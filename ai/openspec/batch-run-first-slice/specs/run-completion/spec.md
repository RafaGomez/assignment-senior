# Spec Delta

## Purpose

Decides when a batch run is finished and tells the downstream step, through a manifest, whether it can start and which items failed.

## ADDED Requirements

### Requirement: Run finishes when no item is left to process
The system SHALL finalize a run only when every item is `succeeded` or `failed`. Finalization SHALL happen exactly once per run, even if several workers or a restarted process try at the same time, and the final status and counts SHALL come from the same consistent view of the items that allowed finalization.

#### Scenario: Items still pending
- **WHEN** at least one item of the run is `pending` or in processing
- **THEN** the run stays `running` and no manifest is written

#### Scenario: Finalize once
- **WHEN** finalization is attempted twice for the same finished run
- **THEN** exactly one manifest is written and the run status changes once

#### Scenario: Item finishes during finalization
- **WHEN** the last open item is recorded as `failed` while finalization is being attempted
- **THEN** either finalization does not happen yet, or it happens with counts that include that failed item; never with counts that miss it

### Requirement: Failure threshold
The system SHALL mark a finished run `succeeded` when the share of `failed` items is at most the configured threshold (default 0.5%), and `failed` otherwise. Every failed item counts toward the share, whatever its reason: bad input (permanent error), empty output, attempts exhausted or lease expired.

#### Scenario: Within threshold
- **WHEN** a run of 1000 items finishes with 5 failed items
- **THEN** the run status is `succeeded`

#### Scenario: Above threshold
- **WHEN** a run of 1000 items finishes with 6 failed items
- **THEN** the run status is `failed`

#### Scenario: Bad input counts
- **WHEN** a run of 1000 items finishes with 4 items failed for bad input and 2 failed after their last temporary error
- **THEN** the failure ratio is 0.6% and the run status is `failed`

### Requirement: No automatic relaunch of a failed run
The system SHALL NOT reprocess, retry or reset a run once it is finalized as `failed`, on its own or when processing is started again for the same run id. Trying again requires a person to request a new run with a new run id.

#### Scenario: Processing a failed run again
- **WHEN** processing is started again for a run whose status is `failed`
- **THEN** no item is claimed or called, the run stays `failed`, `_FAILED.json` is unchanged, and the command reports the run as already failed

#### Scenario: A person tries again
- **WHEN** a person requests a new run `2026-12-retry1` with the same items after run `2026-12` failed
- **THEN** the new run is processed on its own and run `2026-12` and its manifest are unchanged

### Requirement: Manifest for the downstream step
When a run is finalized, the system SHALL write a JSON manifest in a directory of its own for that run (`<output root>/<run id>/`): `_SUCCESS.json` when the run succeeded, `_FAILED.json` when it failed. The manifest SHALL contain the run id, final status, total, succeeded and failed counts, failure ratio, threshold, and the list of failed items with their reason. The downstream step SHALL start only when `_SUCCESS.json` exists.

#### Scenario: Successful run manifest
- **WHEN** a run finishes within the threshold with 2 failed items
- **THEN** `_SUCCESS.json` exists, lists both failed item ids with reasons, and `_FAILED.json` does not exist

#### Scenario: Failed run manifest
- **WHEN** a run finishes above the threshold
- **THEN** `_FAILED.json` exists with the counts and failed items, and `_SUCCESS.json` does not exist

#### Scenario: Manifest written atomically
- **WHEN** the downstream step reads the manifest
- **THEN** it never sees a partially written file, even if two processes write the manifest for the same run at the same time

#### Scenario: Two runs share an output root
- **WHEN** run `a` succeeds and run `b` fails with the same output root
- **THEN** `<root>/a/_SUCCESS.json` and `<root>/b/_FAILED.json` both exist and neither run's directory contains the other's manifest

### Requirement: Run end to end with one command
The system SHALL provide one command that requests a demo run, processes it with the fake API, and prints the final status and manifest path.

#### Scenario: Demo command
- **WHEN** the user runs `python -m batchrun demo --items 200`
- **THEN** the command exits 0 after the run is finalized and prints the run status and the manifest path
