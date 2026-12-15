FROM node:22-alpine AS build
WORKDIR /web
COPY package*.json ./
RUN npm ci --no-fund --no-audit
COPY src ./src
COPY index.html tsconfig*.json vite.config.ts ./
RUN npm run build
FROM nginx:alpine
COPY --from=build /web/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
