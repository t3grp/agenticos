FROM alpine:3.22
RUN apk add --no-cache samba \
 && adduser -D -H reader \
 && mkdir -p /srv/team/docs /srv/outside \
 && printf 'synthetic\n' > '/srv/team/docs/Zażółć 文件.txt' \
 && printf 'outside\n' > /srv/outside/secret.txt \
 && ln -s /srv/outside /srv/team/docs/link \
 && printf 'synthetic-password\nsynthetic-password\n' | smbpasswd -s -a reader
COPY smb.conf /etc/samba/smb.conf
CMD ["smbd", "--foreground", "--no-process-group", "--debug-stdout"]
