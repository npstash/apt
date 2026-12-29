# ADL — apt

- 20261229-01 Opus-5.6/Nestor 0844bfc2b9d5 Sign the Release file with one Ed25519 key without an expiry and without a passphrase
- 20261229-02 Opus-5.6/Nestor 0844bfc2b9d5 The publish workflow signs with a copy of the private key in a secret of the environment github-pages; a vault holds the master copy
- 20261229-03 Opus-5.6 0844bfc2b9d5 Only the deploy job gets the private key; it refuses a key that does not match npstash.sources
- 20261229-04 Opus-5.6/Nestor 0844bfc2b9d5 Each package writes the shared apt source npstash.sources; no separate package owns it
- 20261229-05 Nestor 0844bfc2b9d5 The site also gives npstash.sources, so that a new host can install a package with apt
