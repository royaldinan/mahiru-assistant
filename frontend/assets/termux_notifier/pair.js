const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const fs = require('fs');
const path = require('path');

const AUTH_DIR = path.join(__dirname, 'auth_info_termux');
const logger = pino({ level: 'silent' });

if (!fs.existsSync(AUTH_DIR)) {
    fs.mkdirSync(AUTH_DIR, { recursive: true });
}

async function main() {
    let phone = process.argv[2] || process.env.BOT_PHONE || '085183250750';
    let cleanPhone = phone.replace(/[^0-9]/g, '');
    if (cleanPhone.startsWith('0')) cleanPhone = '62' + cleanPhone.slice(1);

    console.log('🌸 ======================================================');
    console.log('       MAHIRU ASSISTANT — PAIRING WHATSAPP TERMUX        ');
    console.log(`       Nomor Target Bot: +${cleanPhone}                 `);
    console.log('======================================================');

    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

    if (state.creds.registered) {
        console.log('✅ WhatsApp Termux sudah terdaftar sebelumnya!');
        process.exit(0);
    }

    let version = [2, 3000, 1047439582];
    try {
        const vInfo = await fetchLatestWaWebVersion();
        if (vInfo && vInfo.version) version = vInfo.version;
    } catch (e) {}

    let codeRequested = false;

    async function start() {
        const sock = makeWASocket({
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

                if (!state.creds.registered && !codeRequested) {
                    codeRequested = true;
                    setTimeout(async () => {
                        try {
                            console.log(`⏳ Menghubungi server WhatsApp untuk nomor ${cleanPhone}...`);
                            const code = await sock.requestPairingCode(cleanPhone);
                            const formattedCode = code.match(/.{1,4}/g)?.join('-') || code;

                            console.log('\n🌸 ======================================================');
                            console.log('🌸 KODE TAUTAN WHATSAPP TERMUX KAMU:');
                            console.log(`\n         👉  \x1b[1;32m${formattedCode}\x1b[0m  👈\n`);
                            console.log('🌸 ======================================================');
                            console.log('Langkah Menautkan di WhatsApp HP kamu:');
                            console.log('1. Buka WhatsApp (Akun Bot: 085183250750)');
                            console.log('2. Titik Tiga (kanan atas) > Perangkat Tertaut');
                            console.log('3. Tekan "Tautkan Perangkat"');
                            console.log('4. Tekan "Tautkan dengan nomor telepon saja" di bawah layar');
                            console.log(`5. Masukkan kode: ${formattedCode}`);
                            console.log('======================================================');
                            console.log('⏳ Menunggu kamu memasukkan kode di WhatsApp (jangan tutup Termux)...\n');
                        } catch (e) {
                            console.error('❌ Gagal meminta kode pairing:', e.message || e);
                            codeRequested = false;
                        }
                    }, 3000);
                }

                if (connection === 'close') {
                    const statusCode = lastDisconnect?.error?.output?.statusCode;
                    if (statusCode === DisconnectReason.loggedOut) {
                        console.log('❌ Sesi ditolak WhatsApp.');
                        process.exit(1);
                    } else {
                        setTimeout(start, 1500);
                    }
                } else if (connection === 'open') {
                    console.log('\n🌸 ======================================================');
                    console.log(`✅ BERHASIL TERHUBUNG DENGAN WHATSAPP!`);
                    console.log(`   Akun Bot: ${sock.user?.id || cleanPhone}`);
                    console.log('   Sesi login tersimpan aman di Termux.');
                    console.log('======================================================\n');
                    setTimeout(() => process.exit(0), 1500);
                }
            }
        });
    }

    start();
}

main().catch(err => {
    console.error('Fatal pairing error:', err);
    process.exit(1);
});
