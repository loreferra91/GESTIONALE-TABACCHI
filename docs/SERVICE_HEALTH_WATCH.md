# Continuous public health watch

GitHub Actions checks the public, credential-free /api/ health endpoints for
both production and staging every six hours. The checks run independently in
parallel, so a failed production check never skips staging. A failed run
generates a GitHub Actions failure record and can trigger standard repository
Actions notifications if the repository owner has enabled them.

The workflow uses only HTTP GET requests, retries cold starts, validates
both status and database fields, and has no MongoDB, Render or B2 secrets.
It never writes business records, reboots services or deploys code.

HTTP 429 means the endpoint's health is unverified. The checker waits
20/40/60/80 seconds between rate-limited probes unless a valid `Retry-After`
header asks for a shorter or longer wait up to 90 seconds. If the header asks
for more than 90 seconds, the checker stops probing rather than retrying too
early. Persistent 429s fail the job with a distinct "health unverified: rate
limiting" message; they are not reported as proof that the app or database is
down. Other repeated failures and invalid health bodies also fail the job.
Each matrix job has a 12-minute timeout, covering five 40-second requests and
four 90-second waits for its one endpoint.

Limitations:
- The GitHub schedule is best effort; it can be delayed under load.
- HTTP health checks do not prove application-level workflow correctness.
- A Render edge 429 can prevent requests from reaching the application at all.
- Email delivery depends on GitHub notification preferences.
- This is not a Backblaze B2 freshness monitor and cannot detect stale B2
  backups without actual read access. The local B2 monitor remains separate.

Review the Actions runs and configure repository notification preferences
to ensure operators are alerted on failures. Removing the workflow file
reverses the schedule; no schema migration or application rollback needed.
