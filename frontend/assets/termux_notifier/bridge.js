const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const express = require('express');
const fs = require('fs');
const path = require('path');

const PORT = process.env.PORT || 8005;
const AUTH_DIR = path.join(__dirname, 'auth_info_termux');
const logger = pino({ level: 'silent' });

if (!fs.existsSync(AUTH_DIR)) {
    fs.mkdirSync(AUTH_DIR, { recursive: true });
}

let sock = null;
let isConnected = false;
let isConnecting = false;
let connectedUser = null;
let isStandby = false;

const LAPTOP_PING_URL = process.env.LAPTOP_PING_URL || 'http://100.89.31.33:8000/api/ping';

async function checkLaptopStatus() {
    try {
        const controller = new AbortController();
        const t = setTimeout(() => controller.abort(), 2500);
        const res = await fetch(LAPTOP_PING_URL, { signal: controller.signal });
        clearTimeout(t);
        return res.ok;
    } catch (e) {
        return false;
    }
}

async function evaluateStandbyMode() {
    const laptopOnline = await checkLaptopStatus();
    if (laptopOnline) {
        if (!isStandby) {
            console.log('[WA Termux] ⚡ Laptop online di Tailscale (100.89.31.33:8000).');
            console.log('[WA Termux] 💤 Memasuki mode STANDBY untuk mencegah bentrok sesi WhatsApp (440)...');
            isStandby = true;
        }
        if (sock) {
            try {
                sock.end();
            } catch (e) {}
            sock = null;
        }
        isConnected = false;
        isConnecting = false;
    } else {
        if (isStandby) {
            console.log('[WA Termux] 💤 Laptop offline. Mengaktifkan koneksi WhatsApp untuk failover 24/7...');
            isStandby = false;
        }
        if (!isConnected && !isConnecting) {
            startBridge();
        }
    }
}

// 1. Inisialisasi Express API (Localhost Termux Only)
const app = express();
app.use(express.json());

app.get('/status', (req, res) => {
    res.json({
        connected: isConnected,
        user: connectedUser,
        port: PORT
    });
});

app.post('/send', async (req, res) => {
    const { target, message } = req.body;
    if (!target || !message) {
        return res.status(400).json({ status: false, error: 'target dan message wajib diisi' });
    }

    if (!isConnected || !sock) {
        return res.status(503).json({ status: false, error: 'WhatsApp Termux belum terhubung' });
    }

    let cleanTarget = target.replace(/[^0-9]/g, '');
    if (cleanTarget.startsWith('0')) {
        cleanTarget = '62' + cleanTarget.slice(1);
    }
    const targetJid = cleanTarget.includes('@') ? cleanTarget : `${cleanTarget}@s.whatsapp.net`;

    try {
        const sent = await sock.sendMessage(targetJid, { text: message });
        console.log(`[WA Termux] Notifikasi teks terkirim ke ${targetJid}`);
        return res.json({ status: true, id: sent?.key?.id });
    } catch (err) {
        console.error(`[WA Termux] Gagal kirim ke ${targetJid}:`, err);
        return res.status(500).json({ status: false, error: String(err) });
    }
});

// 2. Koneksi ke WhatsApp
async function startBridge() {
    if (isConnecting) return;
    isConnecting = true;

    try {
        const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

        if (!state.creds.registered) {
            console.log('⚠️ WhatsApp Termux belum ditautkan! Jalankan: node pair.js');
            isConnecting = false;
            return;
        }

        let version = [2, 3000, 1047439582];
        try {
            const vInfo = await fetchLatestWaWebVersion();
            if (vInfo && vInfo.version) version = vInfo.version;
        } catch (e) {}

        sock = makeWASocket({
            version,
            auth: {
                creds: state.creds,
                keys: makeCacheableSignalKeyStore(state.keys, logger)
            },
            printQRInTerminal: false,
            logger,
            browser: Browsers.macOS('Safari'),
            syncFullHistory: false,
            markOnlineOnConnect: true,
            connectTimeoutMs: 60000,
            defaultQueryTimeoutMs: 0
        });

        sock.ev.process(async (events) => {
            if (events['creds.update']) {
                await saveCreds();
            }

            if (events['connection.update']) {
                const { connection, lastDisconnect } = events['connection.update'];

                if (connection === 'close') {
                    isConnected = false;
                    isConnecting = false;
                    const statusCode = lastDisconnect?.error?.output?.statusCode;
                    console.log(`[WA Termux] Koneksi terputus (status: ${statusCode}). Mencoba menghubungkan kembali...`);

                    if (statusCode === DisconnectReason.loggedOut) {
                        console.log('❌ Sesi WhatsApp Termux di-logout. Silakan pairing ulang dengan: node pair.js');
                        try { fs.rmSync(AUTH_DIR, { recursive: true, force: true }); } catch (e) {}
                        process.exit(1);
                    } else {
                        setTimeout(startBridge, 3000);
                    }
                } else if (connection === 'open') {
                    isConnected = true;
                    isConnecting = false;
                    connectedUser = sock.user?.id || 'Bot';
                    console.log('\n🌸 ======================================================');
                    console.log(`✅ WHATSAPP TERMUX TERHUBUNG! Akun: ${connectedUser}`);
                    console.log(`   Siap mengirim notifikasi pengingat teks 24/7!`);
                    console.log('======================================================\n');
                }
            }
        });

    } catch (err) {
        console.error('[WA Termux] Error starting bridge:', err);
        isConnecting = false;
        setTimeout(startBridge, 5000);
    }
}

app.listen(PORT, '127.0.0.1', () => {
    console.log(`🌸 Mahiru WA Lite Bridge aktif di http://127.0.0.1:${PORT}`);
    evaluateStandbyMode();
    setInterval(evaluateStandbyMode, 20000);
});
