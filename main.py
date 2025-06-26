import os
import base64
import requests
from flask import Flask, request, jsonify
from dotenv import load_dotenv
from firebase_config import db
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.primitives.asymmetric import padding

load_dotenv()
app = Flask(__name__)

# Load credentials
CONSUMER_KEY = os.getenv("CONSUMER_KEY")
CONSUMER_SECRET = os.getenv("CONSUMER_SECRET")
INITIATOR_NAME = os.getenv("INITIATOR_NAME")
INITIATOR_PASSWORD = os.getenv("INITIATOR_PASSWORD")
SHORTCODE = os.getenv("SHORTCODE")
CERT_PATH = os.getenv("CERT_PATH")
RESULT_URL = os.getenv("RESULT_URL")
QUEUE_TIMEOUT_URL = os.getenv("QUEUE_TIMEOUT_URL")

# 🔐 Generate security credential from initiator password and certificate
def generate_security_credential(password):
    with open(CERT_PATH, 'rb') as f:
        public_key = serialization.load_pem_public_key(f.read())
    encrypted = public_key.encrypt(password.encode(), padding.PKCS1v15())
    return base64.b64encode(encrypted).decode()

# 🔑 Get Safaricom access token
def get_access_token():
    response = requests.get(
        "https://api.safaricom.co.ke/oauth/v1/generate?grant_type=client_credentials",
        auth=(CONSUMER_KEY, CONSUMER_SECRET)
    )
    response.raise_for_status()
    return response.json()["access_token"]

# 🚀 Main B2C route
@app.route("/b2c", methods=["POST"])
def b2c():
    try:
        data = request.get_json()
        user_id = data["user_id"]
        phone = data["phone"]
        amount = data["amount"]

        token = get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        payload = {
            "InitiatorName": INITIATOR_NAME,
            "SecurityCredential": generate_security_credential(INITIATOR_PASSWORD),
            "CommandID": "BusinessPayment",
            "Amount": amount,
            "PartyA": SHORTCODE,
            "PartyB": phone,
            "Remarks": "Withdrawal from Flutter App",
            "QueueTimeOutURL": QUEUE_TIMEOUT_URL,
            "ResultURL": RESULT_URL,
            "Occasion": "FlutterPayout"
        }

        response = requests.post(
            "https://api.safaricom.co.ke/mpesa/b2c/v1/paymentrequest",
            json=payload,
            headers=headers
        )

        result = response.json()

        # 🔥 Log transaction to Firebase
        db.collection("withdrawals").add({
            "user_id": user_id,
            "phone": phone,
            "amount": amount,
            "status": "pending",
            "mpesa_response": result
        })

        return jsonify(result), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ✅ Safaricom Callback Endpoints
@app.route("/result", methods=["POST"])
def result():
    print("✅ MPesa B2C Result:")
    print(request.json)
    return "", 200

@app.route("/timeout", methods=["POST"])
def timeout():
    print("⚠️ Timeout reached:")
    print(request.json)
    return "", 200

if __name__ == "__main__":
    app.run(debug=True, port=5000)
