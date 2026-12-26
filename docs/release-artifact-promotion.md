# v0.11.0 release artifact promotion

Release only the wheel and sdist that passed qualification. The v0.11.0 tag
run does not rebuild or fall back to different files.

1. Keep the exact candidate at canonical `main`. Complete and verify the
   managed qualification before creating the first Release run.
2. Run Release on `main` with `verify_promotion` off (the default). Both
   writers must skip. Record the successful exact run, attempt, and
   `dist-<attempt>` artifact ID. Independently qualify the files downloaded
   from that artifact, and record their filename, byte length and SHA-256.
3. The repository owner approves the exact qualified bytes and posts one
   plain-text qualification comment on [#272](https://github.com/magnus919/hermes-cashew/issues/272),
   or separately authorizes [Droid to deliver that exact comment with a public disclosure](managed-admission.md#delegated-delivery-of-owner-decisions).
   The first line is `CASHEW RELEASE QUALIFICATION v1`. The rest is a JSON object with
   exactly `candidate` (the full Git SHA), `run_id`, `attempt`, `artifact_id`
   (positive JSON integers), and `files`. The `files` object keys are exactly
   `hermes_cashew-0.11.0-py3-none-any.whl` and `hermes_cashew-0.11.0.tar.gz`;
   each value is an object containing `size` (bytes, as an integer) and
   `sha256` (64 lowercase hex characters). Do not wrap the comment in a code
   fence or edit it after posting. It must follow completed source
   qualification and precede the original consumer run, at distinct UTC
   seconds. This is not managed scanner approval or tag authorization.
4. Separately authorize a second main Release dispatch with `verify_promotion`
   on. It checks the same owner record, downloads the approved artifact and
   verifies both files before uploading them as a **new** attempt artifact.
   Archive, wheel-host and managed gates use the new artifact or existing
   verdict as appropriate. Check both writers skipped, and independently
   compare the extracted files with the approved originals. This run cannot
   be the source rehearsal. Do not rerun the original rehearsal after approval.
5. Only with separate publication authorization, push the single new v0.11.0
   tag to the exact canonical candidate. A lightweight tag avoids annotation
   delivery ambiguity. An annotated tag is accepted only if the original push
   event identifies its exact tag object, and that object directly targets the
   candidate. The original source rehearsal artifact must remain available.
   Both writers compare the current tag attempt's files with the qualification
   before writing. After the slow verification steps, they check the managed
   and package approvals against the same fresh tracker read. GitHub repeats
   that check after draft creation, before each upload, and after confirming
   the final draft snapshot before making it public. Each of those checks
   first confirms that the selected managed attempt is still current and
   successful, without downloading the admission archive again. Only the
   exact tag object check follows the final approval check before the publish
   request. The credentialless final check verifies the same exact tag object
   from the original push, not only the commit it points to.

The owner can revoke either a direct or a delegated qualification: post
`CASHEW RELEASE QUALIFICATION REVOCATION v1` followed by one JSON object
with only `approval_url` (the comment permalink). Keep the revocation
comment visible, unedited and unminimized. Withdraw the original qualification
receipt by deleting or minimizing it, not the revocation comment. An edited
or minimized owner revocation that still begins with the marker blocks
promotion even for another candidate: the validator checks revocations
before selecting a candidate's qualification record. The workflow sees
current comment state, not a permanent audit history: deleting the
revocation or editing away its marker can hide it.
The draft, managed run, comment, and ref reads are not atomic with one
another or with the following writes.
Editing, deleting, minimizing, or adding a second qualification record for the
same candidate stops promotion. Do not substitute a later approval into a run,
move the tag, overwrite assets, or retry only failed publisher jobs. If either
destination may have been written, reconcile the public package and any exact
GitHub release/draft read-only before seeking separate recovery authorization.
Treat a failed check after a write as a reconciliation hold. Leave any draft,
uploaded assets and tag in place; verify the public notes, files and install
independently after release.
