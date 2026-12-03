#!/bin/sh

set -e  # needed to handle "exit" correctly

umask 0002
SSL_DIR="/etc/nginx/ssl"
SSL_CERT_PATH="${SSL_DIR}/nginx.crt"
SSL_KEY_PATH="${SSL_DIR}/nginx.key"

if [ "${GENERATE_TLS_CERTIFICATE}" = true ]; then
  target_ssl_dir="/tmp/nginx-ssl"
  mkdir -p "${target_ssl_dir}"
  SSL_CERT_PATH="${target_ssl_dir}/nginx.crt"
  SSL_KEY_PATH="${target_ssl_dir}/nginx.key"
  openssl req  \
      -x509 \
      -nodes \
      -days 365 \
      -newkey rsa:4096 \
      -keyout "${SSL_KEY_PATH}" \
      -out "${SSL_CERT_PATH}" \
      -subj "/C=DE/ST=City/L=City/O=Global Security/OU=IT Department/CN=nginx"
fi

if [ "${USE_TLS}" = true ]; then
  NGINX_CONFIG_SOURCE="/etc/nginx/nginx_TLS.conf"
  NGINX_CONFIG="/tmp/nginx_TLS.conf"
else
  NGINX_CONFIG_SOURCE="/etc/nginx/nginx.conf"
  NGINX_CONFIG="/tmp/nginx.conf"
fi

# envsubst needs the literal variable name so nginx variables remain untouched.
# shellcheck disable=SC2016
envsubst '$AIST_DOMAIN' < "$NGINX_CONFIG_SOURCE" > "$NGINX_CONFIG"

if [ "${USE_TLS}" = true ] && [ "${SSL_CERT_PATH}" != "/etc/nginx/ssl/nginx.crt" ]; then
  sed -i "s|/etc/nginx/ssl/nginx.crt|${SSL_CERT_PATH}|g" "$NGINX_CONFIG"
  sed -i "s|/etc/nginx/ssl/nginx.key|${SSL_KEY_PATH}|g" "$NGINX_CONFIG"
fi

if ! ip -6 addr show dev lo | grep -q 'inet6 ::1'; then
  sed -i '/listen \[::\]:/d' "$NGINX_CONFIG"
fi

if [ "${NGINX_METRICS_ENABLED}" = true ]; then
  sed -i "s/#stub_status/stub_status/g;" $NGINX_CONFIG
  echo "Nginx metrics are enabled"
fi

if [ "${METRICS_HTTP_AUTH_PASSWORD}" != "" ]; then
  sed -i "s/#auth_basic/auth_basic/g;" $NGINX_CONFIG
  rm -rf /etc/nginx/.htpasswd
  openssl_passwd=$(openssl passwd -apr1 "$METRICS_HTTP_AUTH_PASSWORD")
  echo "$METRICS_HTTP_AUTH_USER":"$openssl_passwd" >> /etc/nginx/.htpasswd
  echo "Basic auth is on for user ${HTTP_AUTH_LOGIN}..."
else
  echo "Basic auth is off (HTTP_AUTH_PASSWORD not provided)"
fi

echo "uwsgi_pass ${DD_UWSGI_PASS};" > /run/defectdojo/uwsgi_pass
echo "server ${DD_UWSGI_HOST}:${DD_UWSGI_PORT};" > /run/defectdojo/uwsgi_server

exec nginx -c $NGINX_CONFIG -g "daemon off;"
