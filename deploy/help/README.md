# T3OS help

The existing MkDocs site builds all published English articles, their assets,
search index and generated API reference. Article paths and fragments stay the
same beneath `https://os.t3.group/help/`. Source translations remain in Git but
are not published. Internal design, plan and audit exclusions stay in place.
The two Trail Supply source templates stay in Git; the rendered standalone
demos are published instead, so template image tokens never reach the site.

`make docs-build` and the help image build audit every static HTML href/src,
including HTML/SVG fragment targets. The per-reference report from the make
target is `build/help-links.json`; unresolved paths/fragments fail the build.
Explicit application-home links and external/provenance links remain external.

Build the image in Google Cloud with the repository root as context and
`deploy/help/Dockerfile` as the Dockerfile. This image serves static files on
port 8080; it needs no credentials, database or application environment.
`deploy/help/requirements.txt` pins the direct docs dependencies to the versions
in `backend/uv.lock`. No release workflow is dispatched by this change.

Before releasing the product's new help links, the owning lead must arrange an
existing-host route for `Host(os.t3.group)` and `PathPrefix(/help)` to this image,
with higher priority than the app route. Forward the prefix unchanged. Do not
strip `/help` or use the application's login/locale middleware. No DNS change
is needed. `/healthz` is an internal container probe, not a public route request.
The parent decides the image registry/tag and build/deploy mechanism; neither
an image nor a route has been deployed by this patch.

Verify `/help` redirects to `/help/`, a direct article and fragment work, local
screenshots load, search finds a known article, LICENSE and NOTICE download,
and an unknown article returns 404. Check desktop and mobile widths. Verify the
app's Help, Learn, channel/API references and desktop help links. Existing native
clients need a rebuilt desktop release to receive the new help URL; previously
installed catalogue skills/templates may need their normal update path.

Keep the previous image and route for rollback. Publish and verify the help
route before releasing the app links; roll back the links if hosting fails.

The original Apache-2.0 LICENSE and NOTICE ship in the static site. Imported
article text and screenshots still describe their AgenticOS foundations; the
T3OS heading and support page identify this fork and its upstream attribution.
Third-party asset attribution files remain alongside their assets. External
provider documentation and upstream source/provenance links remain external.
Material loads fonts and Mermaid from third-party CDNs by default; owning the
article domain does not make every third-party resource available offline.
