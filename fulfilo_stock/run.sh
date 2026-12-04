#!/usr/bin/with-contenv bashio
bashio::log.info "Pornesc Fulfilo Stock..."
cd /srv
exec python3 -u -m app.main
