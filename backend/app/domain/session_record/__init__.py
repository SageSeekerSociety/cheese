"""The raw record of what an agent's session did: every record its harness
journaled, kept as it came (NUL aside, which JSONB cannot hold), never
rewritten, and scrubbed of credentials when it is read (`service.read`)."""
