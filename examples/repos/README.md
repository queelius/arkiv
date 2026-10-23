---
name: repos
description: Sample repository metadata from repoindex
datetime: '2026-02-24'
generator: repoindex
contents:
- path: repos.jsonl
  description: Git repository metadata records
arkiv_format: '0.3'
arkiv_writer: arkiv 0.5.0
---

# repos

A small sample of git repository metadata exported by [repoindex](https://github.com/queelius/repoindex).

Each record describes a single repository with language, CI status, and other metadata.

<!-- arkiv:schema:begin -->
## Collections

| Collection | Records | Keys |
| --- | --- | --- |
| repos | 5 | name, description, language, owner, languages, is_clean, has_readme, has_license, has_ci |
<!-- arkiv:schema:end -->
