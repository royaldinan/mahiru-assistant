const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const QRCode = require('qrcode');
const qrcodeTerminal = require('qrcode-terminal');
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const AUTH_DIR = path.join(__dirname, '..', 'frontend', 'assets', 'termux_notifier', 'auth_info_termux');
const QR_PNG = path.join(__dirname, '..', 'frontend', 'assets', 'termux_qr.png');
const QR_HTML = path.join(__dirname, '..', 'frontend', 'assets', 'termux_qr.html');
const STATUS_JSON = path.join(__dirname, '..', 'frontend', 'assets', 'termux_status.json');
const TAR_GZ = path.join(__dirname, '..', 'frontend', 'assets', 'termux_notifier', 'auth_info_termux.tar.gz');

// Jika sesi sebelumnya belum terdaftar (registered: false), bersihkan dulu agar fresh
if (fs.existsSync(AUTH_DIR)) {
    try {
        const credsFile = path.join(AUTH_DIR, 'creds.json');
        if (fs.existsSync(credsFile)) {
            const creds = JSON.parse(fs.readFileSync(credsFile, 'utf8'));
            if (!creds.registered) {
                console.log('Membersihkan sesi belum terdaftar sebelumnya...');
                fs.rmSync(AUTH_DIR, { recursive: true, force: true });
            }
        }
    } catch (e) {}
}

if (!fs.existsSync(AUTH_DIR)) {
    fs.mkdirSync(AUTH_DIR, { recursive: true });
}

function updateStatus(status, details = {}) {
    try {
        fs.writeFileSync(STATUS_JSON, JSON.stringify({ status, ...details, time: Date.now() }));
    } catch (e) {}
}

updateStatus('starting');

function generateHtmlPage() {
    const html = `<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Scan QR WhatsApp Termux</title>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #fff5f7; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 20px; box-sizing: border-box; }
        .card { background: white; padding: 32px; border-radius: 24px; box-shadow: 0 12px 36px rgba(255, 105, 180, 0.18); text-align: center; border: 2px solid #ffd1dc; max-width: 440px; width: 100%; }
        h2 { color: #d81b60; margin: 0 0 10px 0; font-size: 22px; }
        p { color: #555; font-size: 14px; margin: 6px 0; }
        .qr-box { position: relative; width: 280px; height: 280px; margin: 18px auto; background: #fafafa; border: 2px dashed #f8bbd0; border-radius: 16px; display: flex; align-items: center; justify-content: center; overflow: hidden; }
        .qr-img { width: 100%; height: 100%; object-fit: contain; }
        .status-badge { display: inline-block; padding: 6px 14px; border-radius: 20px; font-size: 13px; font-weight: 600; margin-top: 10px; background: #fff0f3; color: #c2185b; }
        .steps { text-align: left; background: #fff0f3; padding: 16px 20px; border-radius: 14px; margin-top: 18px; font-size: 13px; color: #444; }
        .steps ol { margin: 6px 0 0 0; padding-left: 18px; line-height: 1.6; }
        .success { color: #2e7d32; background: #e8f5e9; border: 2px solid #a5d6a7; }
    </style>
</head>
<body>
    <div class="card" id="card">
        <h2>🌸 Tautkan WhatsApp Termux</h2>
        <p>Arahkan kamera WhatsApp Bot ke QR Code ini:</p>
        
        <div class="qr-box" id="qrBox">
            <img src="/static/assets/termux_qr.png?t=${Date.now()}" id="qrImg" class="qr-img" alt="QR Code WhatsApp">
        </div>
        
        <div id="statusBadge" class="status-badge">Menunggu scan... ⏳</div>
        
        <div class="steps">
            <strong>Cara Tautkan di HP:</strong>
            <ol>
                <li>Buka WhatsApp Bot (<b>085183250750</b>) di HP</li>
                <li>Titik Tiga (kanan atas) &gt; <b>Perangkat Tertaut</b></li>
                <li>Tekan tombol <b>Tautkan Perangkat</b></li>
                <li>Arahkan kamera HP ke kotak QR di atas</li>
            </ol>
        </div>
    </div>

    <script>
        // Auto refresh QR image & check connection status
        setInterval(async () => {
            try {
                const res = await fetch('/static/assets/termux_status.json?t=' + Date.now());
                if (res.ok) {
                    const data = await res.json();
                    if (data.status === 'open') {
                        document.getElementById('card').innerHTML = '<h2 style="color: #2e7d32;">✅ BERHASIL TERTAUT!</h2><p style="color: #2e7d32; font-size: 16px;">WhatsApp Termux sudah terhubung sebagai Perangkat Tertaut ke-2.</p><p style="margin-top: 15px; color: #555;">Sekarang kembali ke Termux di HP dan jalankan scriptnya!</p>';
                        return;
                    } else if (data.status === 'qr') {
                        document.getElementById('qrImg').src = '/static/assets/termux_qr.png?t=' + Date.now();
                        document.getElementById('statusBadge').innerText = 'QR Code Diperbarui 🔄 Siap Scan!';
                    }
                }
            } catch (e) {}
        }, 2000);
    </script>
</body>
</html>`;
    fs.writeFileSync(QR_HTML, html, 'utf8');
}

const logger = pino({ level: 'silent' });
let sock = null;

async function startPairing() {
    console.log('Menyiapkan sesi Baileys...');
    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

    if (state.creds.registered) {
        console.log('\n======================================================');
        console.log('✅ WhatsApp Termux sudah terdaftar / tertaut!');
        console.log('======================================================\n');
        updateStatus('open');
        createArchive();
        process.exit(0);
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
        browser: Browsers.macOS('Desktop'),
        syncFullHistory: false,
        markOnlineOnConnect: true,
        connectTimeoutMs: 60000,
        defaultQueryTimeoutMs: 0
    });

    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', async (update) => {
        const { connection, lastDisconnect, qr } = update;

        if (qr) {
            console.log('\n======================================================');
            console.log('  SCAN QR CODE DI BAWAH DENGAN WHATSAPP BOT (HP):');
            console.log('======================================================\n');
            qrcodeTerminal.generate(qr, { small: true });

            try {
                await QRCode.toFile(QR_PNG, qr, { width: 350, margin: 2 });
                generateHtmlPage();
                updateStatus('qr');
                console.log('🌐 QR Code siap di browser: http://localhost:8000/static/assets/termux_qr.html');
            } catch (e) {
                console.error('Error saving QR code:', e);
            }
        }

        if (connection === 'close') {
            const statusCode = lastDisconnect?.error?.output?.statusCode;
            const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
            console.log(`Koneksi ditutup (${statusCode}). Reconnecting: ${shouldReconnect}`);

            if (statusCode === DisconnectReason.loggedOut) {
                console.log('❌ Sesi ditolak / logged out. Membersihkan sesi lama...');
                try { fs.rmSync(AUTH_DIR, { recursive: true, force: true }); } catch (e) {}
                updateStatus('logged_out');
                process.exit(1);
            } else if (shouldReconnect) {
                // SANGAT PENTING: Saat QR discan, WA akan menutup socket pertama (biasanya status 515/restart required)
                // dan klien WAJIB connect ulang untuk menyelesaikan jabat tangan (handshake)!
                console.log('⏳ Menghubungkan ulang untuk menyelesaikan pairing...');
                setTimeout(startPairing, 1500);
            }
        } else if (connection === 'open') {
            console.log('\n======================================================');
            console.log('✅ BERHASIL! WhatsApp Termux sudah tertaut sebagai Perangkat ke-2!');
            console.log(`   ID Akun: ${sock.user?.id || 'OK'}`);
            console.log('======================================================\n');

            updateStatus('open', { user: sock.user?.id });
            createArchive();
            setTimeout(() => {
                process.exit(0);
            }, 3000);
        }
    });
}

function createArchive() {
    console.log('📦 Membuat arsip sesi auth untuk Termux...');
    try {
        const pyScript = `
import tarfile, os
auth_dir = r"${AUTH_DIR}"
out_tar = r"${TAR_GZ}"
with tarfile.open(out_tar, "w:gz") as tar:
    for root, dirs, files in os.walk(auth_dir):
        for f in files:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, auth_dir)
            tar.add(full, arcname=rel)
print("Arsip selesai dibuat:", out_tar)
`;
        execSync(`python -c "${pyScript.replace(/\n/g, ' ')}"`, { stdio: 'inherit' });
    } catch (e) {
        console.error('Gagal membuat arsip:', e);
    }
}

console.log('======================================================');
console.log('  🌸 PAIRING WHATSAPP TERMUX (PERANGKAT TERTAUT KE-2) 🌸');
console.log('======================================================');

startPairing().catch(err => {
    console.error('Fatal error:', err);
    process.exit(1);
});
