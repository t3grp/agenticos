# Build in Google Cloud from the repository root, never on an application VM.
FROM python:3.15-slim AS build
WORKDIR /src
COPY deploy/help/requirements.txt /tmp/help-requirements.txt
RUN pip install --no-cache-dir -r /tmp/help-requirements.txt
COPY mkdocs.yml CHANGELOG.md llms.txt LICENSE NOTICE ./
COPY docs ./docs
COPY scripts ./scripts
COPY backend/app ./backend/app
RUN mkdocs build --strict --site-dir /site \
    && python scripts/check_help_links.py /site --report /tmp/help-links.json

FROM nginxinc/nginx-unprivileged:stable-alpine
COPY deploy/help/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /site /usr/share/nginx/html/help
EXPOSE 8080
