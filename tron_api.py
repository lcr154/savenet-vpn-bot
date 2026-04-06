"""
tron_api.py - USDT TRC20 payment verification via Tron Grid API.
Validates transaction hash, recipient, amount, and confirmation status.
"""

import aiohttp
import logging
from typing import Optional, Dict

logger = logging.getLogger(__name__)

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"  # TRC20 USDT contract
TRON_API = "https://api.trongrid.io/v1"


def _hex_to_tron_address(hex_addr: str) -> str:
    """Convert hex address (0x41...) to TRON Base58Check format (T...)."""
    import hashlib
    import base58

    h = hex_addr.replace("0x", "")
    if len(h) > 40:
        h = h[-40:]
    h = "41" + h
    raw = bytes.fromhex(h)
    checksum = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4]
    return base58.b58encode(raw + checksum).decode()


class TronApi:
    def __init__(self, to_address: str, expected_amount_usdt: float):
        self.to_address = to_address
        self.expected_amount_usdt = expected_amount_usdt
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def check_transaction(self, tx_hash: str) -> Dict:
        """
        Verify USDT TRC20 transaction status.

        Returns:
        {
            "valid": bool,
            "confirmed": bool,
            "amount": float,     # in USDT
            "from": str,
            "to": str,
            "error": str or None,
            "confirmations": int
        }
        """
        session = await self._get_session()

        try:
            resp = await session.get(
                f"{TRON_API}/transactions/{tx_hash}",
                timeout=aiohttp.ClientTimeout(total=10),
            )

            if resp.status == 404:
                return {"valid": False, "confirmed": False, "error": "TX not found",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            try:
                data = await resp.json(content_type=None)
            except ValueError:
                return {"valid": False, "confirmed": False, "error": "Invalid API response",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            tx_info = data.get("transaction", {})
            ret_list = data.get("ret", [{}])
            ret_value = ret_list[0] if ret_list else {}

            if not tx_info or ret_value.get("contractRet") != "SUCCESS":
                return {"valid": False, "confirmed": False,
                        "error": "TX failed or not SUCCESS",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            tx_data = tx_info.get("raw_data", {})
            contracts = tx_data.get("contract", [])

            if not contracts:
                return {"valid": False, "confirmed": False, "error": "No contract in TX",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            contract = contracts[0]
            if contract.get("type") != "TriggerSmartContract":
                return {"valid": False, "confirmed": False,
                        "error": "Not a TriggerSmartContract",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            parameter = contract.get("parameter", {}).get("value", {})
            contract_address = parameter.get("contract_address", "")
            data_hex = parameter.get("data", "")
            caller = tx_data.get("contract", [{}])[0].get("parameter", {}).get("value", {}).get("owner_address", "")

            try:
                contract_addr_decoded = _hex_to_tron_address("0x" + contract_address)
            except Exception:
                contract_addr_decoded = contract_address

            if contract_addr_decoded != USDT_CONTRACT:
                return {
                    "valid": False, "confirmed": False,
                    "error": f"Wrong contract: {contract_addr_decoded}",
                    "amount": 0, "from": "", "to": "", "confirmations": 0
                }

            # Parse TRC20 transfer data
            # Signature: a9059cbb (selector 4 bytes = 8 hex chars)
            # + 32 bytes to_address + 32 bytes amount
            if len(data_hex) < 136:
                return {"valid": False, "confirmed": False, "error": "Invalid data format",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            to_hex = data_hex[8:72]
            amount_hex = data_hex[72:136]

            try:
                to_addr = _hex_to_tron_address("0x" + to_hex)
            except Exception as e:
                return {"valid": False, "confirmed": False,
                        "error": f"Address decode error: {e}",
                        "amount": 0, "from": "", "to": "", "confirmations": 0}

            if to_addr != self.to_address:
                return {
                    "valid": False, "confirmed": False,
                    "amount": 0, "to": to_addr, "from": "",
                    "error": f"Wrong recipient: {to_addr}",
                    "confirmations": 0
                }

            # Convert amount (USDT = 6 decimals)
            amount_usdt = int(amount_hex, 16) / 1e6

            # Check amount (allow 1% tolerance)
            if amount_usdt < self.expected_amount_usdt * 0.99:
                return {
                    "valid": False, "confirmed": False,
                    "amount": amount_usdt, "to": to_addr, "from": "",
                    "error": f"Amount mismatch: got {amount_usdt}, expected {self.expected_amount_usdt}",
                    "confirmations": 0
                }

            confirmation_count = data.get("confirmation_count", 0)
            confirmed = confirmation_count > 0

            return {
                "valid": True,
                "confirmed": confirmed,
                "amount": amount_usdt,
                "from": caller,
                "to": to_addr,
                "error": None,
                "confirmations": confirmation_count,
            }

        except Exception as e:
            logger.error("Tron API error for tx %s: %s", tx_hash, e)
            return {"valid": False, "confirmed": False, "error": str(e),
                    "amount": 0, "from": "", "to": "", "confirmations": 0}
