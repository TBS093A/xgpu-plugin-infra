# Plugin UI authoring

The plugin owns navigation.json, pages/*.json and the scripts for custom views. Tower discovers the root plugin.manifest.json at installation. Both Git discovery and GET /manifest consume the same compiled artifact. After edits run `python ui/build.py` from the plugin root, commit the generated manifest, increment the plugin version and publish the matching service image. Register the new manifest when upgrading. The container build runs `python ui/build.py --check`.

## Standard views

Add a page ID to navigation.json and create pages/<id>.json. Use the existing layout, action, table and form widgets. The host can render these without loading plugin code. Keep secret inputs in a host-managed sealed form. Declare its fields, messages and operation names in the page.

## Custom views (frame v1)

Use pages/prices.json as an example. A stack node has standard children for compatibility, plus the following props.

- operation is the name of a synchronous, read-only operation returning an object with a script string. Serve a fixed reviewed artifact, never a request-supplied path. The operation must belong to this plugin.
- operations lists the exact synchronous read-only operations the view needs. The bundle fetch is separate. All names must also exist in the manifest.
- frame contains version 1, title, height in pixels and a generated sha256. This build script hashes UTF-8 source with normalized LF endings from <page-id>.js. Ship identical script text in the service. Bundle dependencies into that single file (up to 262144 JS string units).
- To use Tower project selection include a {{project_id}} placeholder in the page layout. The host owns the selected project. Never supply project_id in the frame payload.

Inside the frame call `await window.xgpu.read('infra.public_offers', { min_gpu: 1 })`. It returns only the operation output. Use the DOM for display and textContent for external values. One outstanding request and 30 calls per minute are allowed per frame. Use buttons with local handlers. Native form submissions, direct network fetches and external assets are blocked. No parent DOM, browser storage or Tower credentials are provided. Failure to load the pinned script restores the standard children.

Only install reviewed plugins. Digest checks ensure that the script matches the installed manifest, not that the publisher is trusted. The sandbox is not a confidentiality boundary for data deliberately shared with the plugin. Never expose secret reads through this interface. The host requires support for frame v1 once. Additional compatible plugins and view updates ship independently.

## Project actions (frame v2)

For a project-only view set frame.version to 2. Declare read operations in props.operations and write grants in props.actions as objects with an operation field. Include the project placeholder in the layout. Keep the standard children for compatibility. See pages/cloud.json and cloud.js.

Call `await window.xgpu.requestWrite('infra.refresh_catalog', {profile: 'lab'})`. The user must confirm each proposal in the parent dashboard within 60 seconds. Tower binds the active project, checks the current plugin registration and generates a new idempotency key before sending a single submission. Only synchronous idempotent writes without separate approval or admission workflows are eligible. Use flat schema-declared scalar fields. Secrets, project overrides and arbitrary nested payloads are unsupported.

Success returns only the status. Re-read the approved data after success. A rejected promise can also mean the transport failed after submission. Check current status before retrying. Host confirmation is a UI safeguard. Core authorization and plugin-side scope, project and writer checks remain authoritative.
