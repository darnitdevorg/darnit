# Darnit 2026 Roadmap

**Last reviewed:** December 6, 2026

This roadmap summarizes the project's major development areas, recent
improvements, and remaining priorities for 2026. It is based on the
repository changelog, existing TODO items, and open GitHub issues.

Priorities are planning guidance, not committed release dates.

## 1. Major Updates Already Delivered

The following improvements are documented in [CHANGELOG.md](../CHANGELOG.md):

- Improved remediation safety and approval workflows.
- Improved threat-model generation, ranking, and review.
- Expanded framework and plugin capabilities.
- Improved audit result correctness and error handling.
- Improved attestation identity and signing workflows.
- Improved terminal interaction and Windows compatibility.
- Updated governance, installation, and implementation documentation.
- Updated dependencies to address reported vulnerabilities.

These completed changes form the baseline for the remaining roadmap.

## 2. 2026 Development Priorities

### Priority 1: Reliability and Correctness

Improve the accuracy and stability of audit operations.

- [ ] Fix the infinite loop in threat-model diversity rebalancing. ([#855](https://github.com/darnitdevorg/darnit/issues/855))
- [ ] Ensure empty audit and plan filter results return a non-zero exit code. ([#856](https://github.com/darnitdevorg/darnit/issues/856))
- [ ] Fix Unicode output failures on Windows. ([#849](https://github.com/darnitdevorg/darnit/issues/849))
- [ ] Ensure Git and GitHub subprocess output handles UTF-8 correctly on Windows. ([#830](https://github.com/darnitdevorg/darnit/issues/830))
- [ ] Handle invalid project manifests gracefully. ([#829](https://github.com/darnitdevorg/darnit/issues/829))
- [ ] Correct hidden-directory and gitignored-file detection in quality controls. ([#841](https://github.com/darnitdevorg/darnit/issues/841))

### Priority 2: Security and Trust

Strengthen the security boundaries around execution and evidence.

- [ ] Introduce a framework-level approval gate before executing audited project code. ([#824](https://github.com/darnitdevorg/darnit/issues/824))
- [ ] Introduce trusted attestation signer configuration. ([#822](https://github.com/darnitdevorg/darnit/issues/822))
- [ ] Extend attestation storage with read-back capabilities. ([#823](https://github.com/darnitdevorg/darnit/issues/823))
- [ ] Improve attestation signing using available CI credentials. ([#631](https://github.com/darnitdevorg/darnit/issues/631))
- [ ] Improve Anthropic credential-chain support. ([#815](https://github.com/darnitdevorg/darnit/issues/815))

### Priority 3: Documentation and Developer Experience

Make Darnit easier to understand, integrate, and maintain.

- [ ] Complete end-user threat-model documentation. ([#205](https://github.com/darnitdevorg/darnit/issues/205))
- [ ] Document ExecutionContext locking and thread-safety. ([#196](https://github.com/darnitdevorg/darnit/issues/196))
- [ ] Clarify deterministic audit modes and their intended use. ([#505](https://github.com/darnitdevorg/darnit/issues/505))
- [ ] Correct installation and attestation verification instructions. ([#520](https://github.com/darnitdevorg/darnit/issues/520))
- [ ] Resolve hard-coded plugin version reporting. ([#587](https://github.com/darnitdevorg/darnit/issues/587))
- [ ] Improve audit-cache configuration. ([#192](https://github.com/darnitdevorg/darnit/issues/192))

### Priority 4: Future Capabilities

Explore additional functionality and extensibility.

- [ ] Explore post-quantum security assessment capabilities. ([#840](https://github.com/darnitdevorg/darnit/issues/840))
- [ ] Continue evolving hermetic-build verification. ([#227](https://github.com/darnitdevorg/darnit/issues/227))
- [ ] Evaluate configuration layering and organization-wide policy management.
- [ ] Continue improving plugin interoperability and framework extensibility.

## 3. Maintenance and Release Goals

- Keep dependencies updated and address security advisories.
- Maintain test coverage for critical functionality.
- Validate framework specifications against implementations.
- Keep installation and configuration documentation synchronized.
- Review open issues and pull requests regularly.
- Maintain release notes and compatibility information.

## 4. Review and Tracking

Progress should be tracked through GitHub issues and pull requests.

The roadmap should be reviewed periodically by maintainers and updated
when priorities, technical decisions, or project requirements change.

Completed items should link to their merged pull requests or releases.

## 5. References

- [Changelog](../CHANGELOG.md)
- [Project TODO](../TODO.md)
- [Governance](../GOVERNANCE.md)
- [Technical Charter](../CHARTER.md)
- [GitHub Issues](https://github.com/darnitdevorg/darnit/issues)
- [GitHub Pull Requests](https://github.com/darnitdevorg/darnit/pulls)
- [2026 Meeting Notes](meetings/2026/README.md)