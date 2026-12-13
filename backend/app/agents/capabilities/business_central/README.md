# Business Central

Organization account pinned to one tenant, environment and company. Reads
reference data (vendors, accounts, dimensions, tax groups, currencies) and
creates or resumes exactly one unposted purchase-invoice draft per external
key, with read-back verification. No post, approve, delete or vendor-write
tool exists. Draft creation requires approval and write access enabled on
the connection (off by default); dry-run renders the calls and mutates
nothing.
