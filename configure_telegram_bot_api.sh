#!/usr/bin/env bash
# =============================================================================
# Telegram Local Bot API Server Management & Configuration Script
# Supports: API ID/Hash configuration, service restart, status check, logOut
# =============================================================================

ENV_FILE="/etc/telegram-bot-api/telegram-bot-api.env"
SERVICE_NAME="telegram-bot-api"

color_green="\033[0;32m"
color_yellow="\033[1;33m"
color_red="\033[0;31m"
color_cyan="\033[0;36m"
color_reset="\033[0m"

echo_info() { echo -e "${color_cyan}[*] $1${color_reset}"; }
echo_success() { echo -e "${color_green}[✓] $1${color_reset}"; }
echo_warning() { echo -e "${color_yellow}[!] $1${color_reset}"; }
echo_error() { echo -e "${color_red}[✗] $1${color_reset}"; }

check_root() {
    if [ "$(id -u)" -ne 0 ]; then
        echo_error "This script must be run as root (sudo)."
        exit 1
    fi
}

load_env() {
    if [ -f "$ENV_FILE" ]; then
        # shellcheck disable=SC1090
        set -a
        source "$ENV_FILE"
        set +a
    fi
}

show_status() {
    echo_info "Checking status of $SERVICE_NAME..."
    if command -v systemctl >/dev/null 2>&1; then
        systemctl status "$SERVICE_NAME" --no-pager || true
    fi

    local host="${TELEGRAM_HTTP_HOST:-127.0.0.1}"
    local port="${TELEGRAM_HTTP_PORT:-8081}"
    local token="${TELEGRAM_BOT_TOKEN:-}"
    echo ""
    echo_info "Checking HTTP response on ${host}:${port}:"
    if [ -n "$token" ] && curl -s -m 3 "http://${host}:${port}/bot${token}/getMe" | grep -q '"ok":true'; then
        echo_success "TDLib Local Bot API Server is running on http://${host}:${port} (getMe: 200 OK)"
    elif curl -s -m 3 "http://${host}:${port}/healthz" >/dev/null 2>&1; then
        echo_success "Local Bot API Server is running on http://${host}:${port}"
    elif curl -s -m 3 "http://${host}:${port}/" >/dev/null 2>&1; then
        echo_success "Local Bot API Server is listening on http://${host}:${port}"
    else
        echo_warning "No HTTP response received from ${host}:${port} (server may be starting or not running)."
    fi
}

restart_service() {
    echo_info "Reloading systemd configuration and restarting $SERVICE_NAME..."
    if command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload
        systemctl enable "$SERVICE_NAME" 2>/dev/null || true
        systemctl restart "$SERVICE_NAME"
        echo_success "Restarted $SERVICE_NAME successfully."
        sleep 1
        show_status
    else
        echo_error "systemctl is not supported on this system."
    fi
}

stop_service() {
    echo_info "Stopping $SERVICE_NAME..."
    if command -v systemctl >/dev/null 2>&1; then
        systemctl stop "$SERVICE_NAME"
        echo_success "Stopped $SERVICE_NAME."
    fi
}

logout_bot() {
    local token="$1"
    if [ -z "$token" ]; then
        echo -n "Enter Telegram Bot Token to logOut from cloud: "
        read -r token
    fi

    if [ -z "$token" ]; then
        echo_error "Bot Token cannot be empty!"
        return 1
    fi

    echo_info "Sending logOut request to https://api.telegram.org/bot<TOKEN>/logOut ..."
    local resp
    resp=$(curl -s -X POST "https://api.telegram.org/bot${token}/logOut")
    echo_info "Response from Telegram Cloud: $resp"
    if [[ "$resp" == *"\"ok\":true"* ]]; then
        echo_success "LogOut succeeded! Your bot can now connect exclusively to the Local Bot API Server."
    else
        echo_warning "Check the logOut response above. If the bot was never run on cloud or is already logged out, you can ignore this."
    fi
}

configure_interactive() {
    echo "=========================================================="
    echo "       LOCAL TELEGRAM BOT API SERVER CONFIGURATION"
    echo "=========================================================="
    echo "Get your api_id and api_hash at: https://my.telegram.org/apps"
    echo "----------------------------------------------------------"

    load_env

    echo -n "Enter TELEGRAM_API_ID [Current: ${TELEGRAM_API_ID:-Not set}]: "
    read -r input_id
    if [ -n "$input_id" ]; then
        TELEGRAM_API_ID="$input_id"
    fi

    echo -n "Enter TELEGRAM_API_HASH [Current: ${TELEGRAM_API_HASH:-Not set}]: "
    read -r input_hash
    if [ -n "$input_hash" ]; then
        TELEGRAM_API_HASH="$input_hash"
    fi

    echo -n "Enter HTTP Port [Current: ${TELEGRAM_HTTP_PORT:-8081}]: "
    read -r input_port
    if [ -n "$input_port" ]; then
        TELEGRAM_HTTP_PORT="$input_port"
    fi

    mkdir -p "$(dirname "$ENV_FILE")"
    cat <<EOF > "$ENV_FILE"
# =============================================================================
# Local Telegram Bot API Server Configuration
# =============================================================================

TELEGRAM_API_ID=${TELEGRAM_API_ID}
TELEGRAM_API_HASH=${TELEGRAM_API_HASH}

TELEGRAM_HTTP_HOST=${TELEGRAM_HTTP_HOST:-127.0.0.1}
TELEGRAM_HTTP_PORT=${TELEGRAM_HTTP_PORT:-8081}
TELEGRAM_STAT_PORT=${TELEGRAM_STAT_PORT:-8082}

TELEGRAM_DIR=${TELEGRAM_DIR:-/var/lib/telegram-bot-api}
TELEGRAM_TEMP_DIR=${TELEGRAM_TEMP_DIR:-/tmp/telegram-bot-api}

TELEGRAM_LOCAL=${TELEGRAM_LOCAL:-1}
TELEGRAM_LOG_FILE=${TELEGRAM_LOG_FILE:-/var/log/telegram-bot-api.log}
TELEGRAM_VERBOSITY=${TELEGRAM_VERBOSITY:-2}

RUN_MODE=${RUN_MODE:-auto}
DOCKER_IMAGE=${DOCKER_IMAGE:-aiogram/telegram-bot-api:latest}
EOF
    chmod 600 "$ENV_FILE"

    echo_success "Saved configuration to: $ENV_FILE"
    echo ""
    echo -n "Do you want to restart the service now? (y/N): "
    read -r ans
    if [[ "$ans" =~ ^[Yy]$ ]]; then
        restart_service
    fi
}

usage() {
    echo "Usage: $0 [command]"
    echo ""
    echo "Supported commands:"
    echo "  config              : Open interactive configuration for API_ID, API_HASH, Port"
    echo "  restart             : Restart the Telegram Bot API service"
    echo "  status              : Check server health and service status"
    echo "  stop                : Stop the service"
    echo "  logout [BOT_TOKEN]  : Send logOut request to Telegram Cloud"
    echo "  logs                : Stream service logs"
    echo ""
}

check_root
load_env

case "$1" in
    config)
        configure_interactive
        ;;
    restart)
        restart_service
        ;;
    status)
        show_status
        ;;
    stop)
        stop_service
        ;;
    logout)
        logout_bot "$2"
        ;;
    logs)
        if command -v journalctl >/dev/null 2>&1; then
            journalctl -u "$SERVICE_NAME" -f -n 50
        else
            echo_error "journalctl is not available on this system."
            exit 1
        fi
        ;;
    *)
        if [ $# -eq 0 ]; then
            usage
            echo -n "What would you like to do? (1: Configure, 2: Restart, 3: Status, 0: Exit): "
            read -r choice
            case "$choice" in
                1) configure_interactive ;;
                2) restart_service ;;
                3) show_status ;;
                *) exit 0 ;;
            esac
        else
            usage
            exit 1
        fi
        ;;
esac
