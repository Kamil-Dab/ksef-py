import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional, Union

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from ksef.exceptions import (
    KsefAuthenticationError,
    KsefError,
    KsefNetworkError,
    KsefServerError,
    KsefTimeoutError,
    KsefValidationError,
)
from ksef.models import (
    KSEF_CONFIGS,
    InvoiceFormat,
    InvoiceSendRequest,
    InvoiceStatus,
    KsefConfiguration,
    KsefCredentials,
    KsefEnvironment,
    SessionInfo,
    TokenResponse,
)

logger = logging.getLogger(__name__)


class KsefClient:
    """
    Modern async-first client for Poland's National e-Invoice System (KSeF).

    Supports both REST and SOAP endpoints with automatic token management,
    retry logic, and comprehensive error handling.

    Example:
        >>> client = KsefClient(nip="1234567890", env="test")
        >>> ksef_nr = await client.send_invoice(xml_content)
        >>> status = await client.get_status(ksef_nr)
        >>> pdf_path = await client.download(ksef_nr, format="pdf")
    """

    def __init__(
        self,
        nip: str,
        env: Union[str, KsefEnvironment] = KsefEnvironment.TEST,
        token_path: Optional[Union[str, Path]] = None,
        private_key_path: Optional[Union[str, Path]] = None,
        certificate_path: Optional[Union[str, Path]] = None,
        config: Optional[KsefConfiguration] = None,
    ) -> None:
        """
        Initialize KSeF client.

        Args:
            nip: Company NIP number (10 digits)
            env: Environment ("test" or "prod")
            token_path: Path to JWT token file for token-based auth
            private_key_path: Path to private key for challenge-file auth
            certificate_path: Path to certificate for challenge-file auth
            config: Custom configuration (optional)
        """
        self.credentials = KsefCredentials(
            nip=nip,
            environment=KsefEnvironment(env) if isinstance(env, str) else env,
            token_path=str(token_path) if token_path else None,
            private_key_path=str(private_key_path) if private_key_path else None,
            certificate_path=str(certificate_path) if certificate_path else None,
        )

        self.config = config or KSEF_CONFIGS[self.credentials.environment]
        self.session_info = SessionInfo(
            environment=self.credentials.environment,
            nip=self.credentials.nip,
        )

        # HTTP clients (will be initialized on first use)
        self._async_client: Optional[httpx.AsyncClient] = None
        self._sync_client: Optional[httpx.Client] = None

        # Token management
        self._token: Optional[str] = None
        self._token_expires_at: Optional[datetime] = None

        logger.info(
            f"Initialized KSeF client for NIP {self.credentials.nip} "
            f"in {self.credentials.environment.value} environment"
        )

    @property
    def async_client(self) -> httpx.AsyncClient:
        """Get or create async HTTP client."""
        if self._async_client is None:
            self._async_client = httpx.AsyncClient(
                base_url=self.config.base_url,
                timeout=self.config.timeout,
                verify=self.config.verify_ssl,
                headers={
                    "User-Agent": self.config.user_agent,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
        return self._async_client

    @property
    def sync_client(self) -> httpx.Client:
        """Get or create sync HTTP client."""
        if self._sync_client is None:
            self._sync_client = httpx.Client(
                base_url=self.config.base_url,
                timeout=self.config.timeout,
                verify=self.config.verify_ssl,
                headers={
                    "User-Agent": self.config.user_agent,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
        return self._sync_client

    def _load_token_from_file(self) -> Optional[str]:
        """Load token from file if token_path is configured."""
        if not self.credentials.token_path:
            return None

        token_path = Path(self.credentials.token_path)
        if not token_path.exists():
            logger.warning(f"Token file not found: {token_path}")
            return None

        try:
            token_data = json.loads(token_path.read_text())
            expires_at = datetime.fromisoformat(token_data["expires_at"])

            # Check if token is still valid (with 5 minute buffer)
            if expires_at > datetime.now() + timedelta(minutes=5):
                self._token = token_data["token"]
                self._token_expires_at = expires_at
                logger.info("Loaded valid token from file")
                return self._token
            else:
                logger.info("Token in file has expired")

        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning(f"Failed to load token from file: {e}")

        return None

    def _save_token_to_file(self, token: str, expires_at: datetime) -> None:
        """Save token to file if token_path is configured."""
        if not self.credentials.token_path:
            return

        token_path = Path(self.credentials.token_path)
        token_path.parent.mkdir(parents=True, exist_ok=True)

        token_data = {
            "token": token,
            "expires_at": expires_at.isoformat(),
            "nip": self.credentials.nip,
            "environment": self.credentials.environment.value,
        }

        token_path.write_text(json.dumps(token_data, indent=2))
        logger.info(f"Saved token to file: {token_path}")

    async def _ensure_token(self) -> str:
        """Ensure we have a valid authentication token."""
        # Try to load existing token
        if not self._token:
            self._load_token_from_file()

        # Check if current token is still valid
        if (
            self._token
            and self._token_expires_at
            and self._token_expires_at > datetime.now() + timedelta(minutes=5)
        ):
            return self._token

        # Generate new token
        logger.info("Generating new authentication token")
        token_response = await self.generate_token()

        self._token = token_response.token
        self._token_expires_at = token_response.expires_at

        # Save to file if configured
        self._save_token_to_file(self._token, self._token_expires_at)

        return self._token

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=4, max=10),
        reraise=True,
    )
    async def generate_token(self) -> TokenResponse:
        """
        Generate authentication token using KSeF API v2 flow.

        Returns:
            TokenResponse with token and expiration info

        Raises:
            KsefAuthenticationError: If authentication fails
            KsefNetworkError: If network request fails
        """
        try:
            # Step 1: Get challenge
            logger.info("Getting authentication challenge")
            challenge_response = await self.async_client.post("/auth/challenge")
            
            if challenge_response.status_code != 200:
                raise KsefServerError(
                    f"Challenge generation failed with status {challenge_response.status_code}",
                    details=challenge_response.json() if challenge_response.content else {},
                )
            
            challenge_data = challenge_response.json()
            challenge = challenge_data["challenge"]
            timestamp = challenge_data["timestamp"]
            
            logger.info(f"Got challenge: {challenge}")
            
            # Step 2: For now, we'll simulate token-based auth
            # In a real implementation, this would use actual KSeF tokens or certificates
            auth_response = await self.async_client.post(
                "/auth/ksef-token",
                json={
                    "challenge": challenge,
                    "contextIdentifier": {
                        "type": "Nip",
                        "value": self.credentials.nip
                    },
                    "encryptedToken": "simulated_encrypted_token"  # This would be real encrypted token
                }
            )

            if auth_response.status_code == 202:
                auth_data = auth_response.json()
                reference_number = auth_data["referenceNumber"]
                
                # Step 3: Check authentication status
                logger.info(f"Checking auth status for {reference_number}")
                status_response = await self.async_client.get(f"/auth/{reference_number}")
                
                if status_response.status_code == 200:
                    status_data = status_response.json()
                    if status_data["status"]["code"] == 200:
                        # Step 4: Redeem tokens  
                        token_response = await self.async_client.post("/auth/token/redeem")
                        
                        if token_response.status_code == 200:
                            token_data = token_response.json()
                            access_token = token_data["accessToken"]
                            
                            return TokenResponse(
                                token=access_token["token"],
                                expires_at=datetime.fromisoformat(access_token["validUntil"].replace('Z', '+00:00')),
                                session_token=token_data.get("refreshToken", {}).get("token"),
                            )
                        else:
                            raise KsefServerError(
                                f"Token redemption failed with status {token_response.status_code}",
                                details=token_response.json() if token_response.content else {},
                            )
                    else:
                        raise KsefAuthenticationError(
                            f"Authentication failed: {status_data['status']['description']}",
                            details=status_data.get("status", {}).get("details", []),
                        )
                else:
                    raise KsefServerError(
                        f"Status check failed with status {status_response.status_code}",
                        details=status_response.json() if status_response.content else {},
                    )
            else:
                raise KsefServerError(
                    f"Authentication initiation failed with status {auth_response.status_code}",
                    details=auth_response.json() if auth_response.content else {},
                )

        except httpx.TimeoutException as e:
            raise KsefTimeoutError(f"Authentication timed out: {e}") from e
        except httpx.RequestError as e:
            raise KsefNetworkError(f"Network error during authentication: {e}") from e

    async def send_invoice(
        self, xml_content: str, filename: Optional[str] = None
    ) -> str:
        """
        Send invoice to KSeF system using API v2 session flow.

        Args:
            xml_content: Invoice XML content
            filename: Original filename (optional)

        Returns:
            KSeF number assigned to the invoice

        Raises:
            KsefValidationError: If XML validation fails
            KsefAuthenticationError: If authentication fails
            KsefNetworkError: If network request fails
        """
        token = await self._ensure_token()

        try:
            # Step 1: Open interactive session
            logger.info("Opening interactive session")
            session_response = await self.async_client.post(
                "/sessions/online",
                json={
                    "formCode": {
                        "systemCode": "FA (2)",
                        "schemaVersion": "1-0E", 
                        "value": "FA"
                    },
                    "encryption": {
                        "encryptedSymmetricKey": "simulated_key",  # In real implementation, this would be properly encrypted
                        "initializationVector": "simulated_iv"
                    }
                },
                headers={"Authorization": f"Bearer {token}"},
            )

            if session_response.status_code != 201:
                raise KsefServerError(
                    f"Session creation failed with status {session_response.status_code}",
                    details=session_response.json() if session_response.content else {},
                )

            session_data = session_response.json()
            session_ref = session_data["referenceNumber"]
            logger.info(f"Opened session: {session_ref}")

            # Step 2: Send invoice
            logger.info("Sending invoice to session")
            
            # In a real implementation, the invoice would be properly encrypted
            import hashlib
            import base64
            
            xml_bytes = xml_content.encode('utf-8')
            invoice_hash = base64.b64encode(hashlib.sha256(xml_bytes).digest()).decode()
            
            invoice_response = await self.async_client.post(
                f"/sessions/online/{session_ref}/invoices",
                json={
                    "invoiceHash": invoice_hash,
                    "invoiceSize": len(xml_bytes),
                    "encryptedInvoiceHash": invoice_hash,  # Simulated - would be different when encrypted
                    "encryptedInvoiceSize": len(xml_bytes),  # Simulated
                    "encryptedInvoiceContent": base64.b64encode(xml_bytes).decode(),  # Simulated encryption
                    "offlineMode": False
                },
                headers={"Authorization": f"Bearer {token}"},
            )

            if invoice_response.status_code != 202:
                raise KsefValidationError(
                    "Invoice submission failed",
                    details=invoice_response.json() if invoice_response.content else {},
                )

            invoice_data = invoice_response.json()
            invoice_ref = invoice_data["referenceNumber"]
            logger.info(f"Invoice submitted: {invoice_ref}")

            # Step 3: Close session
            logger.info("Closing session")
            close_response = await self.async_client.post(
                f"/sessions/online/{session_ref}/close",
                headers={"Authorization": f"Bearer {token}"},
            )

            if close_response.status_code != 204:
                logger.warning(f"Session close warning: {close_response.status_code}")

            # Step 4: Check invoice status to get KSeF number
            logger.info("Checking invoice status")
            status_response = await self.async_client.get(
                f"/sessions/{session_ref}/invoices/{invoice_ref}",
                headers={"Authorization": f"Bearer {token}"},
            )

            if status_response.status_code == 200:
                status_data = status_response.json()
                ksef_number = status_data.get("ksefNumber")
                if ksef_number:
                    logger.info(f"Invoice processed successfully: {ksef_number}")
                    return ksef_number
                else:
                    # Return reference number if KSeF number not yet available
                    logger.info(f"Invoice submitted, reference: {invoice_ref}")
                    return invoice_ref
            else:
                logger.warning(f"Status check failed: {status_response.status_code}")
                return invoice_ref

        except httpx.TimeoutException as e:
            raise KsefTimeoutError(f"Invoice send timed out: {e}") from e
        except httpx.RequestError as e:
            raise KsefNetworkError(f"Network error during invoice send: {e}") from e

    async def get_status(self, ksef_number: str) -> InvoiceStatus:
        """
        Get status of an invoice by KSeF number using API v2.

        Args:
            ksef_number: KSeF number to check

        Returns:
            Current status of the invoice

        Raises:
            KsefAuthenticationError: If authentication fails
            KsefNetworkError: If network request fails
        """
        token = await self._ensure_token()

        try:
            # In v2, we can get invoice directly by KSeF number
            response = await self.async_client.get(
                f"/invoices/ksef/{ksef_number}",
                headers={"Authorization": f"Bearer {token}"},
            )

            if response.status_code == 200:
                # If we can retrieve the invoice, it exists and is processed
                logger.info(f"Invoice {ksef_number} found and accessible")
                return InvoiceStatus.ACCEPTED
            elif response.status_code == 404:
                raise KsefError(f"Invoice not found: {ksef_number}")
            elif response.status_code == 401:
                raise KsefAuthenticationError("Authentication failed")
            else:
                # For other status codes, assume processing
                logger.info(f"Invoice {ksef_number} status unclear (HTTP {response.status_code})")
                return InvoiceStatus.PENDING

        except httpx.TimeoutException as e:
            raise KsefTimeoutError(f"Status check timed out: {e}") from e
        except httpx.RequestError as e:
            raise KsefNetworkError(f"Network error during status check: {e}") from e

    async def download(
        self,
        ksef_number: str,
        format: Union[str, InvoiceFormat] = InvoiceFormat.PDF,
        output_path: Optional[Union[str, Path]] = None,
    ) -> Path:
        """
        Download invoice from KSeF system using API v2.

        Args:
            ksef_number: KSeF number to download
            format: Download format ("pdf" or "xml") - v2 API returns XML by default
            output_path: Where to save the file (optional)

        Returns:
            Path to the downloaded file

        Raises:
            KsefAuthenticationError: If authentication fails
            KsefNetworkError: If network request fails
        """
        token = await self._ensure_token()
        invoice_format = InvoiceFormat(format) if isinstance(format, str) else format

        try:
            # v2 API endpoint for getting invoice
            response = await self.async_client.get(
                f"/invoices/ksef/{ksef_number}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/xml"  # v2 returns XML format
                },
            )

            if response.status_code == 200:
                # Determine output path
                if output_path is None:
                    # v2 API returns XML, but we keep the format parameter for compatibility
                    extension = "xml"  # v2 primarily returns XML
                    output_path = Path(f"{ksef_number}.{extension}")
                else:
                    output_path = Path(output_path)

                # Save file
                output_path.parent.mkdir(parents=True, exist_ok=True)
                
                # v2 returns XML content directly
                if isinstance(response.content, bytes):
                    output_path.write_bytes(response.content)
                else:
                    output_path.write_text(response.text, encoding='utf-8')

                logger.info(f"Downloaded {ksef_number} to {output_path}")
                return output_path

            elif response.status_code == 404:
                raise KsefError(f"Invoice not found: {ksef_number}")
            elif response.status_code == 401:
                raise KsefAuthenticationError("Authentication failed")
            else:
                raise KsefServerError(
                    f"Download failed with status {response.status_code}",
                    details=response.json() if response.content else {},
                )

        except httpx.TimeoutException as e:
            raise KsefTimeoutError(f"Download timed out: {e}") from e
        except httpx.RequestError as e:
            raise KsefNetworkError(f"Network error during download: {e}") from e

    # Sync wrapper methods
    def send_invoice_sync(
        self, xml_content: str, filename: Optional[str] = None
    ) -> str:
        """Synchronous version of send_invoice."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No event loop running, safe to use asyncio.run()
            return asyncio.run(self.send_invoice(xml_content, filename))
        else:
            # Event loop is running, need to run in thread
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(
                    asyncio.run, self.send_invoice(xml_content, filename)
                )
                return future.result()

    def get_status_sync(self, ksef_number: str) -> InvoiceStatus:
        """Synchronous version of get_status."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No event loop running, safe to use asyncio.run()
            return asyncio.run(self.get_status(ksef_number))
        else:
            # Event loop is running, need to run in thread
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(asyncio.run, self.get_status(ksef_number))
                return future.result()

    def download_sync(
        self,
        ksef_number: str,
        format: Union[str, InvoiceFormat] = InvoiceFormat.PDF,
        output_path: Optional[Union[str, Path]] = None,
    ) -> Path:
        """Synchronous version of download."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No event loop running, safe to use asyncio.run()
            return asyncio.run(self.download(ksef_number, format, output_path))
        else:
            # Event loop is running, need to run in thread
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(
                    asyncio.run, self.download(ksef_number, format, output_path)
                )
                return future.result()

    async def close(self) -> None:
        """Close HTTP clients and clean up resources."""
        if self._async_client:
            await self._async_client.aclose()
            self._async_client = None

        if self._sync_client:
            self._sync_client.close()
            self._sync_client = None

        logger.info("KSeF client closed")

    def __enter__(self) -> "KsefClient":
        """Context manager entry."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Context manager exit."""
        if self._sync_client:
            self._sync_client.close()

    async def __aenter__(self) -> "KsefClient":
        """Async context manager entry."""
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Async context manager exit."""
        await self.close()
