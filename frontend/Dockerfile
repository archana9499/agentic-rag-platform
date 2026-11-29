FROM node:24-bookworm-slim

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json ./
COPY src ./src
COPY public ./public

CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
