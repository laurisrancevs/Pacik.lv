FROM nginx:alpine

COPY index.html /usr/share/nginx/html/index.html
COPY ["address-api/Riga at Blue Hour_ Bridges and Spires.png", "/usr/share/nginx/html/pacik-riga-hero.png"]

EXPOSE 8080

CMD ["sh", "-c", "sed -i 's/listen       80;/listen       8080;/' /etc/nginx/conf.d/default.conf && nginx -g 'daemon off;'"]
