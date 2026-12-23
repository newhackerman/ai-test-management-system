# Multi-stage build for React frontend
# Stage 1: Build dependencies and application
FROM node:24-alpine as builder

# Set build arguments
ARG NODE_ENV=production
ARG VITE_API_BASE_URL
ARG VITE_APP_VERSION

# Set environment variables
ENV NODE_ENV=$NODE_ENV \
    VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_APP_VERSION=$VITE_APP_VERSION

# Install build dependencies
RUN apk add --no-cache \
    git \
    python3 \
    make \
    g++

# Set working directory
WORKDIR /app

# Copy package files
COPY package*.json ./

# Install dependencies (vite etc. are devDependencies, required for the build)
RUN npm ci --include=dev --silent && \
    npm cache clean --force

# Copy source code
COPY . .

# Build application
# vite.config.ts outputs to ../static/dist for local deployment; in Docker
# the builder WORKDIR is /app, so explicitly build into /app/dist instead.
# F-02: empty VITE_API_BASE_URL = same-origin bundle (nginx proxies
# /api to the backend service). Cross-origin deployments MUST pass
# --build-arg VITE_API_BASE_URL=https://api.example.com; warn loudly
# instead of silently baking a localhost fallback (now removed).
RUN if [ -z "$VITE_API_BASE_URL" ]; then \
      echo "WARNING [F-02]: VITE_API_BASE_URL empty; same-origin mode, /api must be reverse-proxied (see nginx.default.conf)"; \
    fi && \
    npm run build -- --outDir /app/dist --emptyOutDir

# Stage 2: Production image with Nginx
FROM nginx:1.25-alpine as production

# Install runtime dependencies
RUN apk add --no-cache \
    curl \
    tzdata

# Copy custom nginx configuration
COPY --chmod=644 nginx.conf /etc/nginx/nginx.conf
COPY --chmod=644 nginx.default.conf /etc/nginx/conf.d/default.conf

# Copy built application from builder stage
COPY --from=builder /app/dist /usr/share/nginx/html

# Copy environment configuration script
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod 755 /docker-entrypoint.sh

# Set permissions for the image's built-in nginx user (uid/gid 101).
# Note: /var/log/nginx/access.log and error.log are symlinks to
# /dev/stdout and /dev/stderr, so only chown the directory itself there.
RUN chown -R nginx:nginx /usr/share/nginx/html && \
    chown -R nginx:nginx /var/cache/nginx && \
    chown nginx:nginx /var/log/nginx && \
    chown -R nginx:nginx /etc/nginx/conf.d

# Switch to non-root user
USER nginx

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:80/health || exit 1

# Expose port
EXPOSE 80

# Start nginx
ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]

# Stage 3: Development image
FROM node:24-alpine as development

# Install development dependencies
RUN apk add --no-cache \
    git \
    curl

# Set working directory
WORKDIR /app

# Copy package files
COPY package*.json ./

# Install all dependencies (including dev)
RUN npm install

# Copy source code
COPY . .

# Expose development port
EXPOSE 5173

# Start development server
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]