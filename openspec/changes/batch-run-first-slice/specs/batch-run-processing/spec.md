# Spec Delta

## Purpose

Processes every item of a requested batch run on its own, with a limit on calls at the same time, retries for temporary failures, and safe recovery when processing stops.

## ADDED Requirements

### Requirement: Request a run
The system SHALL accept a run request made of a run id and a list of item ids with their input, and SHALL store the run and all its items as pending in one step: either all are stored or none. A request with a run id that already exists SHALL be ignored entirely: no item is added, removed or reset, whatever item list it carries.

#### Scenario: New run
- **WHEN** a run is requested with id `2026-12` and 100 items
- **THEN** the run exists with status `running` and 100 items in status `pending`

#### Scenario: Same run requested twice
- **WHEN** run `2026-12` is requested again after 40 of its items succeeded
- **THEN** the run still has 100 items and the 40 succeeded items keep their status and output

#### Scenario: Same run id with a different item list
- **WHEN** run `2026-12` (100 items, already finalized) is requested again with 250 items
- **THEN** the run still has its original 100 items and its final status is unchanged

### Requirement: Reject invalid run requests
The system SHALL reject a run request with an empty item list, and a run id that is not made only of letters, digits, `-`, `_` and `.` (and is not `.` or `..`). Processing a run id that does not exist SHALL fail with a clear error.

#### Scenario: Empty item list
- **WHEN** a run is requested with 0 items
- **THEN** the request fails with an error and no run is stored

#### Scenario: Unsafe run id
- **WHEN** a run is requested with id `../x`
- **THEN** the request fails with an error and no run is stored

#### Scenario: Unknown run
- **WHEN** processing is started for a run id that was never requested
- **THEN** it fails with a "run not found" error

#### Scenario: Run already finalized
- **WHEN** processing is started for a run whose status is `succeeded` or `failed`
- **THEN** no item is processed and the run's status and manifest are unchanged

### Requirement: Idempotency key on every call
Every call to the external API SHALL carry the idempotency key `<run id>:<item id>`, and the key SHALL be the same on every attempt of the item, so a call repeated after a retry, an expired lease or a restart is not applied twice by the API.

#### Scenario: Key reused across attempts
- **WHEN** an item fails with a temporary error on attempt 1 and is called again on attempt 2
- **THEN** both calls carry the key `<run id>:<item id>`

#### Scenario: Key reused after a restart
- **WHEN** processing stops after an item was called but before its result was recorded, and the item is claimed again after a restart
- **THEN** the new call carries the same key as the first one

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
An item in processing SHALL be held by a lease with an expiry time. Every claim, including a claim after an expired lease, SHALL count as an attempt. When a lease expires before a result is recorded, the item SHALL become available again, or SHALL be marked `failed` with reason `max_attempts: lease expired` if it already used the maximum attempts. A result from a worker whose lease is no longer valid SHALL be discarded.

#### Scenario: Process stopped mid-item
- **WHEN** a worker claims an item and stops without recording a result, and the lease expires
- **THEN** a later processing pass claims the item again and it ends `succeeded` or `failed`

#### Scenario: Lease keeps expiring
- **WHEN** an item's lease expires on every attempt (the item crashes its worker or is slower than the lease) and max attempts is 3
- **THEN** after the third expired lease the item ends `failed` with reason `max_attempts: lease expired` and the run can finish

#### Scenario: Stale worker finishes late
- **WHEN** a worker's lease expired, the item was claimed by another worker, and the first worker then reports a result
- **THEN** the first worker's result is discarded and the item's state reflects only the current lease holder

#### Scenario: Restart resumes the run
- **WHEN** processing of a run is stopped and started again with the same run id
- **THEN** only items not yet `succeeded` or `failed` are processed and the run reaches completion

### Requirement: Stop cleanly when interrupted
When processing is interrupted (Ctrl+C or a termination signal), the system SHALL stop claiming new items, let in-flight items finish or be abandoned, leave the run `running` without finalizing it, and exit promptly. An unexpected error in a worker SHALL stop processing with a visible error instead of being silently lost.

#### Scenario: Ctrl+C during a run
- **WHEN** the user presses Ctrl+C while a run is being processed
- **THEN** the process exits within a few seconds, the run is still `running`, no manifest is written, and running the same run id again finishes it

#### Scenario: Worker fails unexpectedly
- **WHEN** a worker hits an error outside the item processing (for example a database error that retrying does not fix)
- **THEN** processing stops with that error reported and the run is not finalized
