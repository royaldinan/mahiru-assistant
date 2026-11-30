const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    downloadMediaMessage,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const express = require('express');
const QRCode = require('qrcode');
const qrcodeTerminal = require('qrcode-terminal');
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const PORT = 8001;
const BACKEND_URL = process.env.BACKEND_URL || `http://127.0.0.1:${process.env.PORT || 8000}`;
const AUTH_DIR = path.join(__dirname, 'auth_info_baileys');
const QR_FILE_PATH = path.join(__dirname, '..', 'frontend', 'assets', 'wa_bridge_qr.png');
const LOG_FILE = path.join(__dirname, 'wa_bridge.log');
const PID_FILE = path.join(__dirname, 'wa_bridge.pid');

// Enforce single instance: periksa PID lama
if (fs.existsSync(PID_FILE)) {
    try {
        const oldPid = parseInt(fs.readFileSync(PID_FILE, 'utf8').trim());
        if (oldPid && oldPid !== process.pid) {
            console.log(`[WA Bridge] Instance lain terdeteksi (PID ${oldPid}). Mematikan instance lama...`);
            try {
                if (process.platform === 'win32') {
                    execSync(`taskkill /F /PID ${oldPid} >nul 2>&1`, { stdio: 'ignore' });
                } else {
                    process.kill(oldPid, 'SIGKILL');
                }
            } catch (e) {}
        }
    } catch (e) {}
}
try { fs.writeFileSync(PID_FILE, String(process.pid)); } catch (e) {}
process.on('exit', () => { try { fs.unlinkSync(PID_FILE); } catch (e) {} });
process.on('SIGINT', () => { try { fs.unlinkSync(PID_FILE); } catch (e) {}; process.exit(); });
process.on('SIGTERM', () => { try { fs.unlinkSync(PID_FILE); } catch (e) {}; process.exit(); });

// Log to file helper
function logToFile(msg) {
    try {
        const timeStr = new Date().toISOString();
        fs.appendFileSync(LOG_FILE, `[${timeStr}] ${msg}\n`);
    } catch (e) {}
}
const origLog = console.log;
const origErr = console.error;
console.log = (...args) => {
    origLog(...args);
    logToFile(args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' '));
};
console.error = (...args) => {
    origErr(...args);
    logToFile('[ERROR] ' + args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' '));
};

let sock = null;
let currentQRBase64 = null;
let currentPairingCode = null;
let isConnected = false;
let connectedUser = null;
let isConnecting = false;
const botSentMsgIds = new Set();

const STARTUP_TIME = Math.floor(Date.now() / 1000);
console.log(`[WA Bridge] Startup timestamp cutoff: ${STARTUP_TIME} (${new Date().toISOString()})`);

const PROCESSED_IDS_FILE = path.join(AUTH_DIR, 'processed_msg_ids.json');
let processedMsgIds = new Set();
try {
    if (fs.existsSync(PROCESSED_IDS_FILE)) {
        const saved = JSON.parse(fs.readFileSync(PROCESSED_IDS_FILE, 'utf8'));
        if (Array.isArray(saved)) {
            processedMsgIds = new Set(saved);
        }
    }
} catch (e) {}

function saveProcessedMsgIds() {
    try {
        const arr = Array.from(processedMsgIds).slice(-3000);
        fs.writeFileSync(PROCESSED_IDS_FILE, JSON.stringify(arr), 'utf8');
    } catch (e) {}
}
setInterval(saveProcessedMsgIds, 60000);

const recentUserMessages = new Map(); // key: sender_text -> timestamp (detik)
const pendingMediaBatches = new Map(); // key: sender -> { timer, sender, remoteJid, pushName, items: [], caption: "" }

async function flushMediaBatch(sender) {
    const batch = pendingMediaBatches.get(sender);
    if (!batch) return;
    pendingMediaBatches.delete(sender);

    const items = batch.items;
    if (items.length === 0) return;

    console.log(`[WA Bridge] Mengirim batch media terkonsolidasi (${items.length} item, caption: "${batch.caption || ''}") dari ${sender}...`);

    const imagesBase64 = items.filter(i => i.imageBase64).map(i => i.imageBase64);
    const documents = items.filter(i => i.documentBase64).map(i => ({ base64: i.documentBase64, name: i.documentName }));
    const audioItem = items.find(i => i.audioBase64);
    const audioBase64 = audioItem ? audioItem.audioBase64 : null;
    const videoItem = items.find(i => i.videoBase64);
    const videoBase64 = videoItem ? videoItem.videoBase64 : null;
    const videoName = videoItem ? videoItem.videoName : null;
    const quotedItem = items.find(i => i.quotedMessage);
    const quotedMessage = quotedItem ? quotedItem.quotedMessage : (batch.quotedMessage || null);

    const payload = {
        sender: batch.sender,
        remote_jid: batch.remoteJid,
        push_name: batch.pushName,
        message: batch.caption || "",
        audio_base64: audioBase64,
        audio_format: audioBase64 ? 'ogg' : null,
        video_base64: videoBase64,
        video_name: videoName,
        image_base64: imagesBase64.length > 0 ? imagesBase64[imagesBase64.length - 1] : null,
        images_base64: imagesBase64,
        document_base64: documents.length > 0 ? documents[0].base64 : null,
        document_name: documents.length > 0 ? documents[0].name : null,
        documents: documents,
        quoted_message: quotedMessage,
        is_album: items.length > 1,
        media_count: items.length
    };

    try {
        const resp = await fetch(`${BACKEND_URL}/api/webhook/whatsapp`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const resData = await resp.json();
        console.log(`[WA Bridge] Batch (${items.length} media) response:`, resData.status, resData.action);
    } catch (err) {
        console.error('[WA Bridge] Error forwarding batch to backend:', err.message);
    }
}
setInterval(() => {
    const now = Math.floor(Date.now() / 1000);
    for (const [k, v] of recentUserMessages.entries()) {
        if (now - v > 60) recentUserMessages.delete(k);
    }
    if (processedMsgIds.size > 5000) {
        const arr = Array.from(processedMsgIds).slice(-2000);
        processedMsgIds = new Set(arr);
        saveProcessedMsgIds();
    }
}, 60000);

// Ensure auth directory exists
if (!fs.existsSync(AUTH_DIR)) {
    fs.mkdirSync(AUTH_DIR, { recursive: true });
}

// Contact Storage & Sync
const CONTACTS_FILE = path.join(AUTH_DIR, 'contacts_store.json');
const contactsStore = new Map(); // key: phone or jid, val: { id, phone, name, notify }
try {
    if (fs.existsSync(CONTACTS_FILE)) {
        const raw = JSON.parse(fs.readFileSync(CONTACTS_FILE, 'utf8'));
        if (typeof raw === 'object' && raw !== null) {
            for (const [k, v] of Object.entries(raw)) {
                contactsStore.set(k, v);
            }
        }
    }
} catch (e) {}

function saveContactsStore() {
    try {
        const obj = Object.fromEntries(contactsStore);
        fs.writeFileSync(CONTACTS_FILE, JSON.stringify(obj, null, 2), 'utf8');
    } catch (e) {}
}

async function syncContactsToBackend() {
    try {
        const uniqueMap = new Map();
        for (const item of contactsStore.values()) {
            if (item && item.phone && item.name) {
                uniqueMap.set(item.phone, item);
            }
        }
        const list = Array.from(uniqueMap.values());
        if (list.length === 0) return;
        await fetch(`${BACKEND_URL}/api/contacts/sync`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ contacts: list })
        });
    } catch (e) {}
}

function processRawContacts(rawContacts) {
    if (!Array.isArray(rawContacts)) return;
    let changed = false;
    for (const c of rawContacts) {
        if (!c || !c.id) continue;
        const jid = c.id;
        if (jid.endsWith('@g.us')) continue; // abaikan grup
        const phone = jid.split('@')[0].replace(/[^0-9]/g, '');
        const existing = contactsStore.get(phone) || contactsStore.get(jid) || {};
        const contactName = (c.name || c.notify || c.verifiedName || existing.name || '').trim();
        const notifyName = (c.notify || existing.notify || '').trim();
        if (contactName || notifyName) {
            const entry = {
                id: jid,
                phone: phone,
                name: contactName || notifyName,
                notify: notifyName
            };
            contactsStore.set(jid, entry);
            if (phone) contactsStore.set(phone, entry);
            changed = true;
        }
    }
    if (changed) {
        saveContactsStore();
        syncContactsToBackend();
    }
}

async function connectToWhatsApp() {
    if (isConnecting) return;
    isConnecting = true;

    try {
        const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

        let version = [2, 3000, 1050574057];
        try {
            const vInfo = await fetchLatestWaWebVersion();
            if (vInfo && vInfo.version) version = vInfo.version;
        } catch (e) {}

        sock = makeWASocket({
            version,
            auth: {
                creds: state.creds,
                keys: makeCacheableSignalKeyStore(state.keys, pino({ level: 'silent' }))
            },
            printQRInTerminal: false,
            logger: pino({ level: 'silent' }),
            browser: Browsers.macOS('Safari'),
            syncFullHistory: false,
            markOnlineOnConnect: true,
            connectTimeoutMs: 60000,
            defaultQueryTimeoutMs: 0
        });

        // Auto request pairing code if BOT_PHONE or PAIRING_PHONE is provided in environment
        const pairingPhone = process.env.BOT_PHONE || process.env.PAIRING_PHONE;
        if (pairingPhone && !state.creds.registered) {
            setTimeout(async () => {
                try {
                    let cleanPhone = pairingPhone.replace(/[^0-9]/g, '');
                    if (cleanPhone.startsWith('0')) cleanPhone = '62' + cleanPhone.slice(1);
                    const code = await sock.requestPairingCode(cleanPhone);
                    currentPairingCode = code;
                    console.log('\n======================================================');
                    console.log(`🌸 KODE PAIRING WHATSAPP: \x1b[1;32m${code}\x1b[0m`);
                    console.log(`   Nomor Target: +${cleanPhone}`);
                    console.log('   Buka WA > Perangkat Tertaut > Tautkan dg nomor telepon');
                    console.log('======================================================\n');
                } catch (e) {
                    console.error('[WA Bridge] Gagal auto pairing code:', e.message || e);
                }
            }, 3000);
        }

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
                const isLoggedOut = statusCode === DisconnectReason.loggedOut;
                const shouldReconnect = !isLoggedOut;
                console.log(`[WA Bridge] Koneksi terputus (status: ${statusCode}). Reconnecting: ${shouldReconnect}`);

                if (isLoggedOut) {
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
                    // Jika 440 (connectionReplaced), tunda 15 detik agar tidak bentrok dengan instance/device lain
                    // Jika 515 (restartRequired), reconnect cepat dalam 1 detik agar handshake pairing tidak timeout
                    let delay = 3000;
                    if (statusCode === 440 || statusCode === DisconnectReason.connectionReplaced) {
                        delay = 15000;
                        console.log(`[WA Bridge] Sesi bentrok/digantikan (status 440). Menunda reconnect selama ${delay/1000}s...`);
                    } else if (statusCode === 515 || statusCode === DisconnectReason.restartRequired) {
                        delay = 1000;
                        console.log(`[WA Bridge] Handshake pairing selesai (status 515). Menghubungkan sesi baru...`);
                    }
                    setTimeout(connectToWhatsApp, delay);
                } else if (isLoggedOut) {
                    console.log('[WA Bridge] Membuka sesi baru untuk scan/pairing...');
                    setTimeout(connectToWhatsApp, 2500);
                }
            } else if (connection === 'open') {
                isConnected = true;
                isConnecting = false;
                currentQRBase64 = null;
                currentPairingCode = null;
                connectedUser = sock.user;
                console.log('\n======================================================');
                console.log(`  MAHIRU WHATSAPP TERHUBUNG! Akun: ${sock.user?.id || 'OK'}`);
                console.log('======================================================\n');

                if (fs.existsSync(QR_FILE_PATH)) {
                    try { fs.unlinkSync(QR_FILE_PATH); } catch (e) {}
                }
            }
        });

        // Contact Sync Events from WhatsApp
        sock.ev.on('contacts.upsert', (newContacts) => {
            console.log(`[WA Bridge] Received ${newContacts?.length || 0} contacts (upsert)`);
            processRawContacts(newContacts);
        });

        sock.ev.on('contacts.update', (updates) => {
            processRawContacts(updates);
        });

        sock.ev.on('messaging-history.set', ({ contacts: histContacts }) => {
            if (histContacts && histContacts.length) {
                console.log(`[WA Bridge] Received ${histContacts.length} contacts from history sync`);
                processRawContacts(histContacts);
            }
        });

        // Handle Incoming Messages (Realtime & Sync Reconnect)
        sock.ev.on('messages.upsert', async ({ messages, type }) => {
            for (const m of messages) {
                if (!m.message) continue;

                const msgId = m.key?.id;
                if (msgId) {
                    // Abaikan jika pesan ini dikirim oleh bot Mahiru sendiri
                    if (botSentMsgIds.has(msgId)) {
                        botSentMsgIds.delete(msgId);
                        continue;
                    }
                    if (processedMsgIds.has(msgId)) {
                        continue;
                    }
                    processedMsgIds.add(msgId);
                }

                // Cek umur pesan & startup cutoff:
                // Abaikan pesan yang dikirim sebelum server bridge dinyalakan (startup cutoff) atau lebih tua dari 30 detik
                const msgTime = m.messageTimestamp ? (typeof m.messageTimestamp === 'number' ? m.messageTimestamp : Number(m.messageTimestamp)) : null;
                const nowSec = Math.floor(Date.now() / 1000);
                if (msgTime) {
                    if (msgTime < STARTUP_TIME - 5) {
                        console.log(`[WA Bridge] Mengabaikan pesan backlog lama (waktu kirim: ${nowSec - msgTime}s lalu, cutoff: ${STARTUP_TIME}): ${msgId}`);
                        continue;
                    }
                    if (nowSec - msgTime > 30) {
                        console.log(`[WA Bridge] Mengabaikan pesan kadaluarsa (>30s): ${msgId}`);
                        continue;
                    }
                }

                const jid = m.key.remoteJid;
                if (!jid || jid.endsWith('@g.us')) continue; // abaikan grup

                const myNum = sock.user?.id?.split(':')[0]?.replace(/[^0-9]/g, '') || '';
                const myLid = sock.user?.lid?.split(':')[0] || '';
                const isSelfChat = jid.includes(myNum) || (myLid && jid.includes(myLid));

                // Jika bukan self-chat dan pesan dari diri sendiri (misal user chat ke kontak lain), abaikan
                if (m.key.fromMe && !isSelfChat) continue;

                const senderRaw = jid.split('@')[0].replace(/[^0-9]/g, '');
                let sender = isSelfChat ? myNum : senderRaw;

                // Resolve LID mapping if remoteJid is @lid
                if (jid.endsWith('@lid')) {
                    const mappingFile = path.join(AUTH_DIR, `lid-mapping-${senderRaw}_reverse.json`);
                    if (fs.existsSync(mappingFile)) {
                        try {
                            const mappedNum = JSON.parse(fs.readFileSync(mappingFile, 'utf8'));
                            if (mappedNum) {
                                console.log(`[WA Bridge] Resolved LID ${senderRaw} -> Phone ${mappedNum}`);
                                sender = String(mappedNum).replace(/[^0-9]/g, '');
                            }
                        } catch (e) {}
                    }
                    if (senderRaw === '189919293137006') {
                        sender = '6281286799319';
                    }
                }

                const isAudio = !!(m.message.audioMessage);
                const isImage = !!(m.message.imageMessage);
                const isDocument = !!(m.message.documentMessage);
                const isVideo = !!(m.message.videoMessage);
                const caption = m.message.imageMessage?.caption ||
                                m.message.videoMessage?.caption ||
                                m.message.documentMessage?.caption || '';
                const text = m.message.conversation ||
                             m.message.extendedTextMessage?.text ||
                             caption ||
                             '';

                // Debounce pesan teks identik dari sender yang sama dalam 8 detik (cegah spam tombol/jaringan beruntun)
                if (!isAudio && !isImage && !isDocument && !isVideo && text.trim()) {
                    const dedupKey = `${sender}_${text.trim().toLowerCase()}`;
                    const lastSent = recentUserMessages.get(dedupKey);
                    if (lastSent && (nowSec - lastSent < 8)) {
                        console.log(`[WA Bridge] Mengabaikan pesan duplikat cepat dari ${sender}: "${text.trim()}"`);
                        continue;
                    }
                    recentUserMessages.set(dedupKey, nowSec);
                }

                console.log(`[WA Bridge] Pesan masuk dari ${sender} (${jid}, Self: ${isSelfChat}): ${isAudio ? '[Voice Note / Audio]' : isImage ? '[Gambar / Foto]' : isVideo ? '[Video]' : isDocument ? '[Dokumen]' : text}`);

                // Capture pushName if available
                const pushName = (m.pushName || '').trim();
                if (pushName && sender) {
                    const existing = contactsStore.get(sender);
                    if (!existing || !existing.name) {
                        const entry = { id: `${sender}@s.whatsapp.net`, phone: sender, name: pushName, notify: pushName };
                        contactsStore.set(sender, entry);
                        contactsStore.set(`${sender}@s.whatsapp.net`, entry);
                        saveContactsStore();
                        syncContactsToBackend();
                    }
                }

                const targetRemoteJid = jid.endsWith('@lid') ? `${sender}@s.whatsapp.net` : jid;

                // Ekstraksi Quoted Message (Context Info) saat pengguna me-reply pesan/media lama
                const contextInfo = m.message.extendedTextMessage?.contextInfo ||
                                    m.message.imageMessage?.contextInfo ||
                                    m.message.videoMessage?.contextInfo ||
                                    m.message.documentMessage?.contextInfo ||
                                    m.message.audioMessage?.contextInfo;

                let quotedData = null;
                if (contextInfo && contextInfo.quotedMessage) {
                    const qm = contextInfo.quotedMessage;
                    const qIsAudio = !!(qm.audioMessage);
                    const qIsImage = !!(qm.imageMessage);
                    const qIsVideo = !!(qm.videoMessage);
                    const qIsDoc = !!(qm.documentMessage);
                    const qCaption = qm.imageMessage?.caption || qm.videoMessage?.caption || qm.documentMessage?.caption || '';
                    const qText = qm.conversation || qm.extendedTextMessage?.text || qCaption || '';

                    let qMediaBase64 = null;
                    let qMediaName = null;
                    let qMediaType = null;

                    if (qIsAudio || qIsImage || qIsVideo || qIsDoc) {
                        qMediaType = qIsAudio ? 'audio' : qIsImage ? 'image' : qIsVideo ? 'video' : 'document';
                        try {
                            const quotedMsgObj = {
                                key: {
                                    remoteJid: targetRemoteJid,
                                    id: contextInfo.stanzaId,
                                    participant: contextInfo.participant
                                },
                                message: qm
                            };
                            const qBuffer = await downloadMediaMessage(
                                quotedMsgObj,
                                'buffer',
                                {},
                                { logger: pino({ level: 'silent' }) }
                            );
                            if (qBuffer && qBuffer.length > 0) {
                                qMediaBase64 = qBuffer.toString('base64');
                                if (qIsDoc) {
                                    qMediaName = qm.documentMessage?.fileName || 'document.pdf';
                                } else if (qIsVideo) {
                                    qMediaName = `quoted_video_${Date.now()}.mp4`;
                                } else if (qIsAudio) {
                                    qMediaName = `quoted_audio_${Date.now()}.ogg`;
                                } else {
                                    qMediaName = `quoted_image_${Date.now()}.jpg`;
                                }
                                console.log(`[WA Bridge] Berhasil download quoted media (${qMediaType}, ${qBuffer.length} bytes)`);
                            }
                        } catch (err) {
                            console.warn('[WA Bridge] Info: Media yang di-quote tidak dapat diunduh (mungkin sudah kedaluwarsa di WA):', err.message);
                        }
                    }

                    quotedData = {
                        stanza_id: contextInfo.stanzaId,
                        participant: contextInfo.participant,
                        text: qText,
                        media_type: qMediaType,
                        media_base64: qMediaBase64,
                        media_name: qMediaName
                    };
                }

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

                let imageBase64 = null;
                if (isImage) {
                    try {
                        const buffer = await downloadMediaMessage(
                            m,
                            'buffer',
                            {},
                            { logger: pino({ level: 'silent' }) }
                        );
                        imageBase64 = buffer.toString('base64');
                        console.log(`[WA Bridge] Berhasil download gambar (${buffer.length} bytes)`);
                    } catch (err) {
                        console.error('[WA Bridge] Gagal download gambar:', err);
                    }
                }

                let videoBase64 = null;
                let videoName = null;
                if (isVideo) {
                    try {
                        const buffer = await downloadMediaMessage(
                            m,
                            'buffer',
                            {},
                            { logger: pino({ level: 'silent' }) }
                        );
                        videoBase64 = buffer.toString('base64');
                        videoName = `video_${Date.now()}.mp4`;
                        console.log(`[WA Bridge] Berhasil download video (${buffer.length} bytes)`);
                    } catch (err) {
                        console.error('[WA Bridge] Gagal download video:', err);
                    }
                }

                let documentBase64 = null;
                let documentName = null;
                if (isDocument) {
                    try {
                        const buffer = await downloadMediaMessage(
                            m,
                            'buffer',
                            {},
                            { logger: pino({ level: 'silent' }) }
                        );
                        documentBase64 = buffer.toString('base64');
                        documentName = m.message.documentMessage?.fileName || 'document.pdf';
                        console.log(`[WA Bridge] Berhasil download dokumen ${documentName} (${buffer.length} bytes)`);
                    } catch (err) {
                        console.error('[WA Bridge] Gagal download dokumen:', err);
                    }
                }

                // 1. Jika pesan berupa Media (Gambar, Video, atau Dokumen): Kumpulkan ke Batch Debounce
                if (isImage || isDocument || isVideo) {
                    let batch = pendingMediaBatches.get(sender);
                    if (!batch) {
                        batch = {
                            sender: sender,
                            remoteJid: targetRemoteJid,
                            pushName: pushName,
                            items: [],
                            caption: caption || text || "",
                            quotedMessage: quotedData
                        };
                        pendingMediaBatches.set(sender, batch);
                    }
                    if (caption && caption.trim()) {
                        batch.caption = caption.trim();
                    } else if (!batch.caption && text && text.trim()) {
                        batch.caption = text.trim();
                    }
                    if (quotedData && !batch.quotedMessage) {
                        batch.quotedMessage = quotedData;
                    }
                    batch.items.push({
                        msgId: msgId,
                        imageBase64: imageBase64,
                        videoBase64: videoBase64,
                        videoName: videoName,
                        documentBase64: documentBase64,
                        documentName: documentName,
                        quotedMessage: quotedData
                    });

                    if (batch.timer) clearTimeout(batch.timer);
                    // Tunggu 1.5 detik: jika ada foto/file berikutnya dalam album, gabungkan jadi satu
                    batch.timer = setTimeout(() => flushMediaBatch(sender), 1500);
                    console.log(`[WA Bridge] Media ditampung ke batch (${batch.items.length} item). Menunggu album selesai...`);
                    continue;
                }

                // 2. Jika pesan Teks dan sedang ada batch media yang buffering: Lampirkan teks sebagai caption batch
                if (!isAudio && !isImage && !isDocument && !isVideo) {
                    const batch = pendingMediaBatches.get(sender);
                    if (batch) {
                        batch.caption = text.trim();
                        if (quotedData && !batch.quotedMessage) {
                            batch.quotedMessage = quotedData;
                        }
                        if (batch.timer) clearTimeout(batch.timer);
                        // Percepat pengiriman batch karena caption teks lanjutan sudah diterima
                        batch.timer = setTimeout(() => flushMediaBatch(sender), 600);
                        console.log(`[WA Bridge] Teks lanjutan ("${text.trim()}") ditempelkan ke batch media pending.`);
                        continue;
                    }
                }

                // 3. Jika pesan Voice Note / Audio dan ada batch pending, flush batch dulu lalu kirim audio
                if (isAudio && pendingMediaBatches.has(sender)) {
                    await flushMediaBatch(sender);
                }

                // 4. Kirim pesan biasa (Teks atau Voice Note tunggal) ke backend Mahiru
                try {
                    const payload = {
                        sender: sender,
                        remote_jid: targetRemoteJid,
                        push_name: pushName,
                        message: text,
                        audio_base64: audioBase64,
                        audio_format: isAudio ? 'ogg' : null,
                        video_base64: videoBase64,
                        video_name: videoName,
                        image_base64: imageBase64,
                        document_base64: documentBase64,
                        document_name: documentName,
                        quoted_message: quotedData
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
        qr_image: currentQRBase64,
        pairing_code: currentPairingCode
    });
});

// 1b. Request Pairing Code (Tanpa scan QR)
app.post('/pair', async (req, res) => {
    let { phone } = req.body;
    if (!phone) {
        return res.status(400).json({ status: false, error: 'Nomor HP WhatsApp diperlukan' });
    }
    let cleanPhone = phone.replace(/[^0-9]/g, '');
    if (cleanPhone.startsWith('0')) {
        cleanPhone = '62' + cleanPhone.slice(1);
    }
    if (cleanPhone.length < 10) {
        return res.status(400).json({ status: false, error: 'Nomor HP tidak valid' });
    }

    if (isConnected) {
        return res.json({ status: true, already_connected: true, user: connectedUser });
    }

    if (!sock) {
        return res.status(503).json({ status: false, error: 'WhatsApp socket belum siap' });
    }

    try {
        const code = await sock.requestPairingCode(cleanPhone);
        currentPairingCode = code;
        console.log('\n======================================================');
        console.log(`🌸 KODE PAIRING WHATSAPP: \x1b[1;32m${code}\x1b[0m`);
        console.log(`   Nomor Target: +${cleanPhone}`);
        console.log('   Buka WA > Perangkat Tertaut > Tautkan dg nomor telepon');
        console.log('======================================================\n');
        return res.json({ status: true, code, phone: cleanPhone });
    } catch (err) {
        console.error('[WA Bridge] Error requesting pairing code:', err);
        return res.status(500).json({ status: false, error: err.message || String(err) });
    }
});

// 2. Send Message / Audio / Image / Document / Video Endpoint
app.post('/send', async (req, res) => {
    const { target, message, audio_path, image_path, video_path, document_path } = req.body;
    if (!target) {
        return res.status(400).json({ status: false, error: 'Target is required' });
    }

    if (!isConnected || !sock) {
        return res.status(503).json({ status: false, error: 'WhatsApp is not connected' });
    }

    let targetJid = target;
    if (targetJid.includes('@lid')) {
        const lidNum = targetJid.split('@')[0].replace(/[^0-9]/g, '');
        const mappingFile = path.join(AUTH_DIR, `lid-mapping-${lidNum}_reverse.json`);
        let resolved = null;
        if (fs.existsSync(mappingFile)) {
            try {
                resolved = JSON.parse(fs.readFileSync(mappingFile, 'utf8'));
            } catch (e) {}
        }
        if (!resolved && lidNum === '189919293137006') {
            resolved = '6281286799319';
        }
        if (resolved) {
            targetJid = `${String(resolved).replace(/[^0-9]/g, '')}@s.whatsapp.net`;
            console.log(`[WA Bridge] Converted outgoing LID ${target} -> ${targetJid}`);
        }
    }
    if (!targetJid.includes('@')) {
        let cleanTarget = targetJid.replace(/[^0-9]/g, '');
        if (cleanTarget.startsWith('08')) {
            cleanTarget = '628' + cleanTarget.slice(2);
        }
        targetJid = `${cleanTarget}@s.whatsapp.net`;
    }

    try {
        // 0. Kirim Dokumen jika ada (misal File Word .docx, PDF, dll)
        if (document_path && fs.existsSync(document_path)) {
            try {
                const docBuffer = fs.readFileSync(document_path);
                const fileName = path.basename(document_path);
                let mimeType = 'application/octet-stream';
                if (fileName.endsWith('.docx')) mimeType = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
                else if (fileName.endsWith('.pdf')) mimeType = 'application/pdf';
                else if (fileName.endsWith('.xlsx')) mimeType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
                else if (fileName.endsWith('.pptx')) mimeType = 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
                else if (fileName.endsWith('.txt')) mimeType = 'text/plain';

                const sentDoc = await sock.sendMessage(targetJid, {
                    document: docBuffer,
                    mimetype: mimeType,
                    fileName: fileName,
                    caption: message || undefined
                });
                if (sentDoc?.key?.id) {
                    botSentMsgIds.add(sentDoc.key.id);
                }
                console.log(`[WA Bridge] Document sent to ${targetJid}: ${fileName}`);
            } catch (err) {
                console.error('[WA Bridge] Error sending document:', err);
            }
        }
        // 1. Kirim Video jika ada (misal Rekaman Layar Layar Laptop MP4)
        else if (video_path && fs.existsSync(video_path)) {
            try {
                const vidBuffer = fs.readFileSync(video_path);
                const isTooLarge = vidBuffer.length > 60 * 1024 * 1024;
                let sentVid;
                if (isTooLarge) {
                    sentVid = await sock.sendMessage(targetJid, {
                        document: vidBuffer,
                        mimetype: 'video/mp4',
                        fileName: path.basename(video_path),
                        caption: message || undefined
                    });
                } else {
                    sentVid = await sock.sendMessage(targetJid, {
                        video: vidBuffer,
                        caption: message || undefined,
                        mimetype: 'video/mp4'
                    });
                }
                if (sentVid?.key?.id) {
                    botSentMsgIds.add(sentVid.key.id);
                }
                console.log(`[WA Bridge] Video sent to ${targetJid}: ${path.basename(video_path)}`);
            } catch (err) {
                console.error('[WA Bridge] Error sending video:', err);
            }
        }
        // 2. Kirim Gambar jika ada (misal Screenshot Layar atau Foto CCTV)
        else if (image_path && fs.existsSync(image_path)) {
            try {
                const imgBuffer = fs.readFileSync(image_path);
                const sentImg = await sock.sendMessage(targetJid, {
                    image: imgBuffer,
                    caption: message || undefined
                });
                if (sentImg?.key?.id) {
                    botSentMsgIds.add(sentImg.key.id);
                }
                console.log(`[WA Bridge] Image sent to ${targetJid}`);
            } catch (err) {
                console.error('[WA Bridge] Error sending image:', err);
            }
        } else if (message) {
            // 2. Kirim Pesan Teks biasa jika tidak ada gambar
            const sent = await sock.sendMessage(targetJid, { text: message });
            if (sent?.key?.id) {
                botSentMsgIds.add(sent.key.id);
            }
            console.log(`[WA Bridge] Text sent to ${targetJid}`);
        }

        // 3. Kirim Audio / Voice Note jika ada
        if (audio_path && fs.existsSync(audio_path)) {
            const tempOgg = path.join(__dirname, `out_${Date.now()}.ogg`);
            try {
                // Convert to WhatsApp native Opus OGG
                execSync(`ffmpeg -y -i "${audio_path}" -c:a libopus -b:a 32k -vn "${tempOgg}"`, { stdio: 'ignore' });
                if (fs.existsSync(tempOgg)) {
                    const audioBuffer = fs.readFileSync(tempOgg);
                    const sentAudio = await sock.sendMessage(targetJid, {
                        audio: audioBuffer,
                        mimetype: 'audio/ogg; codecs=opus',
                        ptt: true // Real voice note waveform!
                    });
                    if (sentAudio?.key?.id) {
                        botSentMsgIds.add(sentAudio.key.id);
                    }
                    console.log(`[WA Bridge] Native Voice Note sent to ${targetJid}`);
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

// 3. Contacts List Endpoint
app.get('/contacts', (req, res) => {
    const uniqueMap = new Map();
    for (const item of contactsStore.values()) {
        if (item && item.phone) uniqueMap.set(item.phone, item);
    }
    const list = Array.from(uniqueMap.values());
    res.json({ status: true, count: list.length, contacts: list });
});

// 4. Logout / Reset Sesi Endpoint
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
