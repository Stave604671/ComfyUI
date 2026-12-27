FROM nginx:1.27-alpine

COPY docker/nginx.docker.conf /etc/nginx/conf.d/default.conf
