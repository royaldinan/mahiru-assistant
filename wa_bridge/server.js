const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    downloadMediaMessage
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const express = require('express');
const QRCode = require('qrcode');
const qrcodeTerminal = require('qrcode-terminal');
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const PORT = 8001;
const BACKEND_URL = process.env.BACKEND_URL || `http://127.0.0.1:${process.env.PORT || 7860}`;
const AUTH_DIR = path.join(__dirname, 'auth_info_baileys');
const QR_FILE_PATH = path.join(__dirname, '..', 'frontend', 'assets', 'wa_bridge_qr.png');

let sock = null;
let currentQRBase64 = null;
let isConnected = false;
let connectedUser = null;
let isConnecting = false;
const botSentMsgIds = new Set();

// Ensure auth directory exists
if (!fs.existsSync(AUTH_DIR)) {
    fs.mkdirSync(AUTH_DIR, { recursive: true });
}

async function connectToWhatsApp() {
    if (isConnecting) return;
    isConnecting = true;

    try {
        const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

        sock = makeWASocket({
            auth: state,
            printQRInTerminal: false,
            logger: pino({ level: 'silent' }),
            browser: ['Mahiru Assistant', 'Desktop', '1.0.0'],
            syncFullHistory: false,
            markOnlineOnConnect: true
        });

        sock.ev.on('creds.update', saveCreds);

        sock.ev.on('connection.update', async (update) => {
            const { connection, lastDisconnect, qr } = update;

            if (qr) {
                console.log('\n======================================================');
                console.log('  SCAN QR CODE DI BAWAH LEWAT WHATSAPP (PERANGKAT TERTAUT)');
                console.log('======================================================\n');
                qrcodeTerminal.generate(qr, { small: true });

                try {
                    currentQRBase64 = await QRCode.toDataURL(qr);
                    await QRCode.toFile(QR_FILE_PATH, qr);
                    console.log(`[WA Bridge] QR code disimpan ke: ${QR_FILE_PATH}`);
                } catch (e) {
                    console.error('[WA Bridge] Error saving QR image:', e);
                }
            }

            if (connection === 'close') {
                isConnected = false;
                connectedUser = null;
                const statusCode = lastDisconnect?.error?.output?.statusCode;
                const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
                console.log(`[WA Bridge] Koneksi terputus (status: ${statusCode}). Reconnecting: ${shouldReconnect}`);

                if (statusCode === DisconnectReason.loggedOut) {
                    console.log('[WA Bridge] Logged out. Menghapus sesi lama...');
                    try {
                        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
                    } catch (e) {}
                    if (fs.existsSync(QR_FILE_PATH)) {
                        try { fs.unlinkSync(QR_FILE_PATH); } catch (e) {}
                    }
                }

                isConnecting = false;
                if (shouldReconnect) {
                    setTimeout(connectToWhatsApp, 3000);
                }
            } else if (connection === 'open') {
                isConnected = true;
                isConnecting = false;
                currentQRBase64 = null;
                connectedUser = sock.user;
                console.log('\n======================================================');
                console.log(`  MAHIRU WHATSAPP TERHUBUNG! Akun: ${sock.user?.id || 'OK'}`);
                console.log('======================================================\n');

                if (fs.existsSync(QR_FILE_PATH)) {
                    try { fs.unlinkSync(QR_FILE_PATH); } catch (e) {}
                }
            }
        });

        // Handle Incoming Messages
        sock.ev.on('messages.upsert', async ({ messages, type }) => {
            if (type !== 'notify') return;

            for (const m of messages) {
                if (!m.message) continue;

                // Abaikan jika pesan ini dikirim oleh bot Mahiru sendiri
                if (m.key.id && botSentMsgIds.has(m.key.id)) {
                    botSentMsgIds.delete(m.key.id);
                    continue;
                }

                const jid = m.key.remoteJid;
                if (!jid || jid.endsWith('@g.us')) continue; // abaikan grup

                const myNum = sock.user?.id?.split(':')[0]?.replace(/[^0-9]/g, '') || '';
                const myLid = sock.user?.lid?.split(':')[0] || '';
                const isSelfChat = jid.includes(myNum) || (myLid && jid.includes(myLid));

                // Jika bukan self-chat dan pesan dari diri sendiri (misal user chat ke kontak lain), abaikan
                if (m.key.fromMe && !isSelfChat) continue;

                const sender = isSelfChat ? myNum : jid.split('@')[0].replace(/[^0-9]/g, '');
                const isAudio = !!(m.message.audioMessage);
                const text = m.message.conversation ||
                             m.message.extendedTextMessage?.text ||
                             '';

                console.log(`[WA Bridge] Pesan masuk dari ${sender} (Self: ${isSelfChat}): ${isAudio ? '[Voice Note / Audio]' : text}`);

                let audioBase64 = null;
                if (isAudio) {
                    try {
                        const buffer = await downloadMediaMessage(
                            m,
                            'buffer',
                            {},
                            { logger: pino({ level: 'silent' }) }
                        );
                        audioBase64 = buffer.toString('base64');
                        console.log(`[WA Bridge] Berhasil download audio (${buffer.length} bytes)`);
                    } catch (err) {
                        console.error('[WA Bridge] Gagal download audio:', err);
                    }
                }

                // Kirim ke backend Mahiru
                try {
                    const payload = {
                        sender: sender,
                        message: text,
                        audio_base64: audioBase64,
                        audio_format: isAudio ? 'ogg' : null
                    };

                    const resp = await fetch(`${BACKEND_URL}/api/webhook/whatsapp`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(payload)
                    });

                    const resData = await resp.json();
                    console.log('[WA Bridge] Backend response:', resData.status, resData.action);
                } catch (err) {
                    console.error('[WA Bridge] Error forwarding to backend:', err.message);
                }
            }
        });

    } catch (e) {
        console.error('[WA Bridge] Setup error:', e);
        isConnecting = false;
        setTimeout(connectToWhatsApp, 5000);
    }
}

// Express HTTP Server for API communication with FastAPI
const app = express();
app.use(express.json({ limit: '50mb' }));
app.use(express.urlencoded({ extended: true, limit: '50mb' }));

// 1. Status & QR Endpoint
app.get('/status', (req, res) => {
    res.json({
        connected: isConnected,
        user: connectedUser,
        has_qr: !!currentQRBase64,
        qr_image: currentQRBase64
    });
});

// 2. Send Message / Audio Endpoint
app.post('/send', async (req, res) => {
    const { target, message, audio_path } = req.body;
    if (!target) {
        return res.status(400).json({ status: false, error: 'Target is required' });
    }

    if (!isConnected || !sock) {
        return res.status(503).json({ status: false, error: 'WhatsApp is not connected' });
    }

    let cleanTarget = target.replace(/[^0-9]/g, '');
    if (cleanTarget.startsWith('08')) {
        cleanTarget = '628' + cleanTarget.slice(2);
    }
    const jid = `${cleanTarget}@s.whatsapp.net`;

    try {
        // 1. Kirim Pesan Teks
        if (message) {
            const sent = await sock.sendMessage(jid, { text: message });
            if (sent?.key?.id) {
                botSentMsgIds.add(sent.key.id);
            }
            console.log(`[WA Bridge] Text sent to ${jid}`);
        }

        // 2. Kirim Audio / Voice Note jika ada
        if (audio_path && fs.existsSync(audio_path)) {
            const tempOgg = path.join(__dirname, `out_${Date.now()}.ogg`);
            try {
                // Convert to WhatsApp native Opus OGG
                execSync(`ffmpeg -y -i "${audio_path}" -c:a libopus -b:a 32k -vn "${tempOgg}"`, { stdio: 'ignore' });
                if (fs.existsSync(tempOgg)) {
                    const audioBuffer = fs.readFileSync(tempOgg);
                    const sentAudio = await sock.sendMessage(jid, {
                        audio: audioBuffer,
                        mimetype: 'audio/ogg; codecs=opus',
                        ptt: true // Real voice note waveform!
                    });
                    if (sentAudio?.key?.id) {
                        botSentMsgIds.add(sentAudio.key.id);
                    }
                    console.log(`[WA Bridge] Native Voice Note sent to ${jid}`);
                }
            } catch (err) {
                console.error('[WA Bridge] Error sending native voice note:', err);
            } finally {
                if (fs.existsSync(tempOgg)) {
                    try { fs.unlinkSync(tempOgg); } catch (e) {}
                }
            }
        }

        return res.json({ status: true, message: 'Message sent successfully' });
    } catch (e) {
        console.error('[WA Bridge] Send error:', e);
        return res.status(500).json({ status: false, error: e.toString() });
    }
});

// 3. Logout / Reset Sesi Endpoint
app.post('/logout', async (req, res) => {
    try {
        if (sock) {
            await sock.logout();
        }
    } catch (e) {}
    try {
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
    } catch (e) {}
    isConnected = false;
    connectedUser = null;
    currentQRBase64 = null;
    setTimeout(connectToWhatsApp, 1000);
    res.json({ status: true, message: 'Session cleared. Generating new QR...' });
});

app.listen(PORT, '0.0.0.0', () => {
    console.log(`[WA Bridge API] Standby di http://localhost:${PORT}`);
    connectToWhatsApp();
});
