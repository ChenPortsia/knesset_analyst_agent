# Option B: Google Cloud

Not the chosen host (PLAN §13: the Windows home server); kept as the fallback.

1. **VM:** an `e2-standard-4` (4 vCPU, 16 GB) in `me-west1` (Tel Aviv), Debian 12, a 100 GB
   balanced persistent disk, Docker Engine + the compose plugin. Nightly disk snapshots (a
   snapshot schedule on the disk) and a billing budget alert.
2. **First check the Knesset answers from the VM** (it geo-blocks some addresses):

   ```bash
   curl -sI "https://knesset.gov.il/Odata/ParliamentInfo.svc/KNS_Person?\$top=1" | head -1
   ```

   - `200`: the VM runs everything, as on the home server (`deploy/home-server.md` §2–3, 5).
   - Blocked: ingestion stays at home (`make refresh` on the Mac), and the VM gets a nightly
     `make backup` + `make restore`, or runs only the UI and agents against the restored data.
3. **Exposure:** never an open port. Cloudflare Tunnel + Access (email allowlist), or
   Identity-Aware Proxy in front of the VM; the UI's login still applies.
