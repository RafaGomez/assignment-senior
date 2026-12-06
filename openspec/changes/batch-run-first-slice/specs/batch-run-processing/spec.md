# Spec Delta

## Purpose

Processes every item of a requested batch run on its own, with a limit on calls at the same time, retries for temporary failures, and safe recovery when processing stops.

## ADDED Requirements

### Requirement: Request a run
The system SHALL accept a run request made of a run id and a list of item ids with their input, and SHALL store every item as pending. A request with a run id that already exists SHALL NOT create new items or reset finished ones.

#### Scenario: New run
- **WHEN** a run is requested with id `2026-12` and 100 items
- **THEN** the run exists with status `running` and 100 items in status `pending`

#### Scenario: Same run requested twice
- **WHEN** run `2026-12` is requested again after 40 of its items succeeded
- **THEN** the run still has 100 items and the 40 succeeded items keep their status and output

### Requirement: Limit on calls at the same time
The system SHALL never have more items in processing at the same time than the configured concurrency limit.

#### Scenario: Limit respected
- **WHEN** a run with 50 items is processed with a concurrency limit of 5
- **THEN** the fake API never sees more than 5 calls in progress at once

### Requirement: Retry temporary failures
The system SHALL retry an item whose processing failed with a temporary error, waiting longer after each attempt, up to a configured maximum number of attempts. After the last attempt fails, the item SHALL be marked `failed` with the last error.

#### Scenario: Temporary error then success
- **WHEN** an item fails with a temporary error on attempt 1 and succeeds on attempt 2
- **THEN** the item ends `succeeded` with 2 attempts recorded

#### Scenario: Attempts exhausted
- **WHEN** an item fails with a temporary error on every attempt up to the maximum
- **THEN** the item ends `failed` with reason `max_attempts` and the last error message

### Requirement: Do not retry permanent failures
The system SHALL mark an item `failed` after one attempt when processing reports a permanent error (bad input).

#### Scenario: Bad input
- **WHEN** processing an item raises a permanent error
- **THEN** the item ends `failed` with 1 attempt and the error as reason

### Requirement: Empty output is not a success
The system SHALL treat a processing result with empty output as a permanent failure with reason `empty_output`.

#### Scenario: Empty output
- **WHEN** the fake API returns an empty result for an item
- **THEN** the item ends `failed` with reason `empty_output` and is listed among failed items

### Requirement: Recover items left in the middle of processing
An item in processing SHALL be held by a lease with an expiry time. When the lease expires before a result is recorded, the item SHALL become available to process again. A result from a worker whose lease is no longer valid SHALL be discarded.

#### Scenario: Process stopped mid-item
- **WHEN** a worker claims an item and stops without recording a result, and the lease expires
- **THEN** a later processing pass claims the item again and it ends `succeeded` or `failed`

#### Scenario: Stale worker finishes late
- **WHEN** a worker's lease expired, the item was claimed by another worker, and the first worker then reports a result
- **THEN** the first worker's result is discarded and the item's state reflects only the current lease holder

#### Scenario: Restart resumes the run
- **WHEN** processing of a run is stopped and started again with the same run id
- **THEN** only items not yet `succeeded` or `failed` are processed and the run reaches completion
