"""Genera un par de claves VAPID para las notificaciones push.

Ejecuta:  python scripts/generar_vapid.py
Copia las dos claves que imprime en las variables de entorno del hosting:
    VAPID_PUBLIC_KEY   y   VAPID_PRIVATE_KEY
(La pública también se usa en el navegador; el script la deja lista.)
"""
import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def main():
    clave = ec.generate_private_key(ec.SECP256R1())

    # Privada en formato "raw" (32 bytes) -> base64url, que es lo que espera pywebpush.
    priv_num = clave.private_numbers().private_value
    priv_raw = priv_num.to_bytes(32, "big")

    pub = clave.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )  # 65 bytes (0x04 + X + Y)

    print("VAPID_PUBLIC_KEY =", _b64(pub))
    print("VAPID_PRIVATE_KEY =", _b64(priv_raw))


if __name__ == "__main__":
    main()
