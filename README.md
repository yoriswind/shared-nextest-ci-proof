# Shared Nextest ranking proof

This repository contains an original small Rust workspace and an isolated GitHub-hosted comparison. The Photo-style fixture filters exact tests from the archive inventory. The Vector-style fixture assigns packages to fixed shards. Both compare ordinary and ranked execution on their exact same merge and archive, including a deliberate unchanged related failure. The cutoff demonstration reports decisions without omitting work. Results describe these fixtures and their specific runners.

The shared action bytes come from the candidate commit printed in each proof job. The selector is the sibling from that same source. The runner builds one dependency-free fixture archive per matrix job. No maintainer gate is configured here.
