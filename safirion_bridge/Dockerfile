FROM node:22-bookworm-slim
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund
COPY core.js core.test.js server.js ./
RUN npm test
ENV NODE_ENV=production
CMD ["node","server.js"]
