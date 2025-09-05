import os
import base64
import requests
import logging
from datetime import datetime
from flask import Flask, request, jsonify
from dotenv import load_dotenv
from firebase_config import db
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from firebase_admin import auth  # ✅ REQUIRED FOR VERIFICATION

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

load_dotenv()
app = Flask(__name__)

# 🔐 Load credentials from environment
CONSUMER_KEY = os.getenv("CONSUMER_KEY")
CONSUMER_SECRET = os.getenv("CONSUMER_SECRET")
INITIATOR_NAME = os.getenv("INITIATOR_NAME")
INITIATOR_PASSWORD = os.getenv("INITIATOR_PASSWORD")
SHORTCODE = os.getenv("SHORTCODE")
CERT_PATH = os.getenv("CERT_PATH")
RESULT_URL = os.getenv("RESULT_URL")
QUEUE_TIMEOUT_URL = os.getenv("QUEUE_TIMEOUT_URL")

# ✅ Normalize phone number to 2547XXXXXXXX format for M-Pesa
def normalize_mpesa_number(phone):
    phone = str(phone).strip().replace(" ", "")
    # Remove leading '+'
    if phone.startswith("+"):
        phone = phone[1:]
    # If already in 254XXXXXXXXX format
    if phone.startswith("254") and len(phone) == 12:
        return phone
    # If starts with 0 and length 10 (e.g., 0712345678, 0112345678)
    if phone.startswith("0") and len(phone) == 10:
        return "254" + phone[1:]
    # If starts with 7 or 1 and length 9 (e.g., 712345678, 112345678)
    if (phone.startswith("7") or phone.startswith("1")) and len(phone) == 9:
        return "254" + phone
    # fallback: return as is
    return phone

# 🔐 Firebase Token Verification
def get_authenticated_user():
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise Exception("Authorization header missing or invalid")
    id_token = auth_header.split("Bearer ")[-1]
    try:
        decoded_token = auth.verify_id_token(id_token)
        logger.info(f"User authenticated: {decoded_token.get('uid')}")
        return decoded_token  # contains 'uid', 'email', etc.
    except Exception as e:
        logger.error(f"Token verification failed: {str(e)}")
        raise Exception("Invalid or expired token")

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

# 🚀 Secure B2C payout route
@app.route("/b2c", methods=["POST"])
def b2c():
    try:
        # ✅ 1. Authenticate user with Firebase token
        user = get_authenticated_user()
        user_id = user["uid"]
        logger.info(f"Processing B2C payout for user: {user_id}")

        # ✅ 2. Extract payout details from request
        data = request.get_json()
        phone = data.get("phone")
        amount = data.get("amount")

        # ✅ Normalize phone number for M-Pesa
        phone = normalize_mpesa_number(phone)

        # ✅ 3. Get Safaricom Access Token
        token = get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        # ✅ 4. Build Safaricom Payload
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

        # ✅ 5. Send to Safaricom
        response = requests.post(
            "https://api.safaricom.co.ke/mpesa/b2c/v1/paymentrequest",
            json=payload,
            headers=headers
        )

        result = response.json()

        # ✅ 6. Log to Firebase with enhanced metadata
        withdrawal_doc = {
            "user_id": user_id,
            "phone": phone,
            "amount": amount,
            "status": "pending",
            "mpesa_response": result,
            "created_at": datetime.utcnow(),
            "request_id": result.get("ConversationID", ""),
            "originator_conversation_id": result.get("OriginatorConversationID", "")
        }
        
        doc_ref = db.collection("withdrawals").add(withdrawal_doc)
        logger.info(f"Withdrawal logged to Firebase: {doc_ref[1].id}")

        return jsonify({"success": True, "result": result, "withdrawal_id": doc_ref[1].id}), 200

    except Exception as e:
        logger.error(f"B2C payout error: {str(e)}")
        return jsonify({"success": False, "error": str(e)}), 500

# ✅ Safaricom Callbacks
@app.route("/result", methods=["POST"])
def result():
    try:
        result_data = request.json
        logger.info(f"MPesa B2C Result: {result_data}")
        
        # Process the result and update Firebase
        if result_data and "Result" in result_data:
            result_info = result_data["Result"]
            conversation_id = result_info.get("ConversationID", "")
            result_code = result_info.get("ResultCode", "")
            
            # Update withdrawal status in Firebase
            if conversation_id:
                withdrawals = db.collection("withdrawals").where("request_id", "==", conversation_id).get()
                for withdrawal in withdrawals:
                    withdrawal.reference.update({
                        "status": "completed" if result_code == "0" else "failed",
                        "result_code": result_code,
                        "result_data": result_info,
                        "processed_at": datetime.utcnow()
                    })
                    logger.info(f"Updated withdrawal {withdrawal.id} with result code {result_code}")
        
        return "", 200
    except Exception as e:
        logger.error(f"Error processing result callback: {str(e)}")
        return "", 500

@app.route("/timeout", methods=["POST"])
def timeout():
    try:
        timeout_data = request.json
        logger.warning(f"MPesa B2C Timeout: {timeout_data}")
        
        # Process timeout and update Firebase
        if timeout_data and "Result" in timeout_data:
            result_info = timeout_data["Result"]
            conversation_id = result_info.get("ConversationID", "")
            
            # Update withdrawal status to timeout
            if conversation_id:
                withdrawals = db.collection("withdrawals").where("request_id", "==", conversation_id).get()
                for withdrawal in withdrawals:
                    withdrawal.reference.update({
                        "status": "timeout",
                        "timeout_data": result_info,
                        "processed_at": datetime.utcnow()
                    })
                    logger.info(f"Updated withdrawal {withdrawal.id} with timeout status")
        
        return "", 200
    except Exception as e:
        logger.error(f"Error processing timeout callback: {str(e)}")
        return "", 500

# 🏥 Health Check Endpoint
@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "service": "payment-service",
        "version": "1.0.0"
    }), 200

# 📊 Analytics Endpoint
@app.route("/analytics/withdrawals", methods=["GET"])
def get_withdrawal_analytics():
    try:
        # Get withdrawal statistics
        withdrawals = db.collection("withdrawals").get()
        
        total_withdrawals = len(withdrawals)
        total_amount = sum(doc.to_dict().get("amount", 0) for doc in withdrawals)
        
        status_counts = {}
        for doc in withdrawals:
            status = doc.to_dict().get("status", "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
        
        return jsonify({
            "total_withdrawals": total_withdrawals,
            "total_amount": total_amount,
            "status_breakdown": status_counts,
            "timestamp": datetime.utcnow().isoformat()
        }), 200
        
    except Exception as e:
        logger.error(f"Analytics error: {str(e)}")
        return jsonify({"error": str(e)}), 500

# 🔁 Local Dev Entry Point
if __name__ == "__main__":
    app.run(debug=True, port=5000)