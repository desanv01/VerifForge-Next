# Release qualification checklist

Use the [upgrade roadmap](UPGRADE_ROADMAP.md) to track the work required for a reproducible VerifForge Next release. The [support matrix](SUPPORT_MATRIX.md) and [evidence guide](DEMO.md) distinguish the configurations with retained evidence from current qualification.

- [ ] Reproduce installation from a clean pinned checkout with the documented tool, dependency and schema versions.
- [ ] Demonstrate one supported local workflow through the current API and browser. Retain the exact input, independent verdict, replay, candidate comparison and report.
- [ ] Check cancellation, duplicate delivery and recovery at the agreed boundaries. Verify ownership, cleanup and preservation of earlier results.
- [ ] Publish scoped evaluation results with comparable budgets, measured outcomes, exclusions and reproduction steps.
- [ ] Review capabilities, known limits, replay links, upstream notices and first-party license. Screen released artifacts for secrets and private inputs.

Follow [provenance](PROVENANCE.md) and [evaluation](EVALUATION.md) when preparing release material.
