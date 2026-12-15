# ModelTrace v6

Copyright (c) 2026 xqy2006. Distributed under the [MIT license](LICENSE).

Eval pins [xqy2006/ModelTrace at 09a0ae5009d943aa6cb5dd3c914b83b7e70826ac](https://github.com/xqy2006/ModelTrace/tree/09a0ae5009d943aa6cb5dd3c914b83b7e70826ac). This directory supplies offline numerical inference for one-time follow-ups. No upstream network client or server is used.

| Local asset | Source at this revision | Upstream SHA-256 |
| --- | --- | --- |
| `bank.json` | `data/unified_bank.json`, unchanged | `77e3a4b469ffdd8de4a546cc790cf71b72caf6e3de777ccb82e2ce9d39b697f7` |
| `v6_portable.py` | `v6_portable.py`, unchanged | `cf2369603747d69a8b838468bf0d812b9d5e3b4f7b17ad23f366ce863883b3bd` |
| `challenges.py` | `fingerprint.py`, only the challenge generator and its helper, with local imports and attribution | `906341494521cb9c191c036c51e785c87f164b85ca326c2b203740a336cf9a1c` |
| `LICENSE` | `LICENSE`, unchanged | `238afb57e498990742f84b9ce6167b4e256ac06104a9938ce953bc41c14bea51` |

Eval verifies the packaged bytes, selects the upstream strict operating point, and imposes additional requirements on sample completeness and independence before stopping any drawing requests. See [the local policy](../../../docs/fullblood.md). Results are behavioral observations under the actual gateway conditions.
