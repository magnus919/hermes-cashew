# Hermes 1.1.0 compatibility boundaries

The managed qualification target is Hermes Agent tag [v1.1.0] at peeled
commit `064c0c9df2d1df27a813b5978bcd11fd757dcb2d`. The older
`990473a79c6b0396b0a648fdd85ee8f7a5c267d3` flat, development, and
wheel-with-overlay lifecycle job remains a regression check. Its pin is a
tested baseline, not a claim that every earlier Hermes release is supported.

| Surface | Status | Why Cashew uses it |
| --- | --- | --- |
| [MemoryProvider] and legacy `register(ctx)` | Documented provider contract | Hermes discovers and creates the provider; the existing callbacks own tool schemas, per-session recall/sync, compaction notification, and shutdown. The beta SDK is not needed for the legacy loader. |
| `spawn_context_thread` from the [MemoryProvider module] | Documented threading contract, optional on older hosts | Keep the submitting profile's context variables in background extraction. Cashew falls back to a copied context when the Hermes helper is absent. |
| Tagged host [command-line plugin manager], `memory setup`, `backup`, and `import` | Public commands | The release lane invokes them as a user would. It reads the install and environment records only to assert provenance; those reads are not production adapter dependencies. |
| `agent.auxiliary_client.get_text_auxiliary_client`; scoped home/secret checks in `hermes_constants`; raw config reads in `hermes_cli.config` | Host implementation seams | Preserve Hermes' provider-credential resolution, explicit auxiliary role admission, caller profile scope, and model-free fallback. The raw config read also avoids relying on last-known-good data for an inactive or unreadable profile. Retire these calls only when a public interface provides the same profile, secret and fail-closed semantics on the supported hosts. |
| `plugins.memory.parked_provider_notice` | Optional host implementation seam | Follow Hermes' disabled/parked provider reason without taking ownership of profile activation. |
| `cron.jobs.create_job`, `list_jobs`, `remove_job`, and `use_cron_store` | Host implementation seams | Reconcile exactly one owned per-profile script job and preserve unrelated jobs. The public [cron API] offers named prompt jobs, not a non-agent script callback; replacing the job with a prompt would change how and where maintenance runs. |
| `hermes_agent.memory_providers` | Dedicated packaged-provider discovery contract | Native owner-managed wheel discovery is a separate gate from directory installation. The older wheel-with-development-overlay probe alone is not evidence of native discovery. |

The managed lane covers the standard in-process provider layout. It does not
qualify `plugins.isolation: host`, a managed hosted activity launcher, or
headless packaged variants. Hermes can forbid in-process imports when hosted
isolation is selected; profile-local script execution, child-worker launch
and credential routing are not assumed equivalent in that mode. Do not infer
support from successful in-process discovery. No SDK migration or new memory
archival guarantee is implied by this qualification.

See [the managed lane](../integration/README.md#managed-hermes-110-release-lane)
for the pinned upgrade and restore steps and the distinction between a
tracking update and a pinned artifact replacement.

[v1.1.0]: https://github.com/NousResearch/hermes-agent/releases/tag/v1.1.0
[MemoryProvider]: https://hermesagent.com/docs/developer-guide/memory-provider-plugin
[MemoryProvider module]: https://github.com/NousResearch/hermes-agent/blob/v1.1.0/agent/memory_provider.py
[command-line plugin manager]: https://hermesagent.com/docs/user-guide/features/plugins
[cron API]: https://github.com/NousResearch/hermes-agent/blob/v1.1.0/cron/plugin_api.py
