FROM node:22-alpine AS base
WORKDIR /src

LABEL org.opencontainers.image.source="https://github.com/HrushikeshAnandSarangi/f8n"
LABEL org.opencontainers.image.description="f8n visual trading agent builder & observability UI"
LABEL org.opencontainers.image.licenses="MIT"

ARG NEXT_PUBLIC_API_URL=http://localhost:8000/api
ARG NEXT_PUBLIC_SOCKET_URL=http://localhost:8000
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
ENV NEXT_PUBLIC_SOCKET_URL=${NEXT_PUBLIC_SOCKET_URL}

COPY package.json package-lock.json .npmrc ./
RUN npm ci

COPY . .
RUN npm run build

EXPOSE 3000
CMD ["npm", "run", "start"]
