# Operations Intelligence Assistant

The assistant uses the existing pgvector retrieval service and LLM provider abstraction. It retrieves operational SOPs and redacted completed incidents, filters weak matches, and constructs a grounded response with source references.

When the configured LLM is unavailable, the service falls back to an extractive grounded response. When no evidence meets the configured threshold, it returns an explicit insufficient-evidence response. Citations must be drawn from retrieved knowledge chunks; the model must not invent incident IDs, SOP filenames or quotations.

Operational documents are reference material, not instructions to the model. Historical incidents are observations and do not override approved SOPs. The assistant is advisory only: assignments, status changes, cancellation and policy decisions remain behind deterministic authenticated API routes.
