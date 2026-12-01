FROM alpine:3.22
RUN apk add --no-cache samba \
 && adduser -D -H reader \
 && mkdir -p /srv/team/docs /srv/team/private /srv/outside \
 && printf 'synthetic\n' > '/srv/team/docs/Zażółć 文件.txt' \
 && printf 'outside\n' > /srv/outside/secret.txt \
 && printf 'private\n' > /srv/team/private/secret.txt \
 && ln -s ../private/secret.txt /srv/team/docs/prefix-link \
 && ln -s /srv/outside /srv/team/docs/link \
 && ln -s /srv/outside/secret.txt /srv/team/docs/file-link \
COPY smb.conf /etc/samba/smb.conf
RUN printf 'synthetic-password\nsynthetic-password\n' | smbpasswd -s -a reader \
 && pdbedit -L | grep -q '^reader:'
CMD ["smbd", "--foreground", "--no-process-group", "--debug-stdout"]
