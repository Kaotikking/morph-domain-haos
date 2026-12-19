# Native Frame bindings

Native Frame routes have no installation defaults. Configure them through the integration options flow. Options are stored in the installation config entry and survive HACS source updates; never commit real installation options to this public repository.

The `frame_bindings` field accepts JSON with exactly `frame_contracts` and `owner_targets` maps (or `{}` to disable routing). Both maps must name the same existing Frame identities. Owner targets are exact ESPHome native service prefixes. Contracts must match every validated suffix; arbitrary service redirection and inferred enrollment are rejected. This config does not enroll a Frame, grant custody or issue a device command. Missing native services remain an explicit upgrade boundary.

Dashboard display overrides belong in private Lovelace card configuration as `founder_aliases`; per-Morph `aliases` and persisted presentation names retain precedence. No room, device, address, credential, or installation binding belongs in public source.

This source is a deployment candidate. Publication is not installation, physical verification, or OTA approval. Preserve complete durable state and establish exact predecessor recovery before activation. The only native Frame packet is complete canonical nine-Core SERN; paging is transport framing, not a second packet language.
