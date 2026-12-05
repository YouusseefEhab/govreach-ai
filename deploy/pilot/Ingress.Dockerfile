FROM node:24-alpine AS build
WORKDIR /frontend
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html vite.config.ts tsconfig.json tsconfig.app.json tsconfig.node.json ./
COPY src/ ./src/
COPY public/ ./public/
RUN npm run build

FROM nginx:1.28-alpine
COPY --from=build /frontend/dist/ /usr/share/nginx/html/
RUN rm /etc/nginx/conf.d/default.conf
COPY --from=ingressconfig ingress.conf.template /etc/nginx/pilot.conf.template
COPY --from=ingressconfig security-headers.conf /etc/nginx/pilot-security.conf
COPY --from=ingressconfig ingress.sh /usr/local/bin/marketpilot-ingress
ENTRYPOINT ["sh", "/usr/local/bin/marketpilot-ingress"]
