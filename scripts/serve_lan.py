"""Keep the CRM bound to the current private IPv4 of one LAN interface."""
import ipaddress
import argparse
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time

from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / '.env'
NETWORKS = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
stopping = False


def request_stop(signum, frame):
    global stopping
    stopping = True


def private_address(interface):
    commands = []
    if platform.system() == 'Darwin':
        commands.append(['/usr/sbin/ipconfig', 'getifaddr', interface])
    commands.extend((['ip', '-4', '-o', 'addr', 'show', 'dev', interface], ['ifconfig', interface]))
    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
            candidates = re.findall(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?', result.stdout)
            for value in candidates:
                address = ipaddress.ip_interface(value).ip if '/' in value else ipaddress.ip_address(value)
                if address.version == 4 and any(address in network for network in NETWORKS):
                    return str(address)
        except (ValueError, OSError, subprocess.TimeoutExpired, IndexError):
            continue
    return None


def validate_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise SystemExit('HOST 必须为明确的回环或私网 IP 地址') from None
    private = (address.is_loopback or
               (address.version == 4 and any(address in network for network in NETWORKS)) or
               (address.version == 6 and address in ipaddress.ip_network('fc00::/7')))
    if not private or address.is_unspecified:
        raise SystemExit('仅允许绑定明确的回环或私网 IP，禁止通配地址和公网 IP')
    return str(address)


def stop_child(child):
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=12)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def main(argv=None):
    parser = argparse.ArgumentParser(description='跟随局域网网卡地址运行 CRM')
    parser.add_argument('--host', help='固定绑定的回环或私网 IP，例如 127.0.0.1')
    parser.add_argument('--interface', help='自动检测时使用的网卡，默认读取 LAN_INTERFACE 或 en0')
    args = parser.parse_args([] if argv is None else argv)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    child = None
    current = None
    try:
        while not stopping:
            config = dotenv_values(ENV_FILE)
            interface = args.interface or config.get('LAN_INTERFACE') or 'en0'
            target = validate_host(args.host) if args.host else private_address(interface)
            if target != current or (target and (child is None or child.poll() is not None)):
                stop_child(child)
                child = None
                current = target
                if target:
                    if config.get('HOST') != target:
                        set_key(ENV_FILE, 'HOST', target, quote_mode='never')
                        os.chmod(ENV_FILE, 0o600)
                    environment = dict(os.environ, HOST=target, PYTHONUNBUFFERED='1')
                    child = subprocess.Popen([sys.executable, str(ROOT / 'run.py')], cwd=ROOT, env=environment)
                    print(f'[LAN] {interface} -> {target}; server pid={child.pid}', flush=True)
                else:
                    print(f'[LAN] {interface}: waiting for a private IPv4 address', flush=True)
            time.sleep(3)
    finally:
        stop_child(child)


if __name__ == '__main__':
    main(sys.argv[1:])
