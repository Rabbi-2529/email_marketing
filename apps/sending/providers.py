"""Handing a finished email to a mail service. Everything above this works the same
whichever service is used."""

import re
import smtplib
import ssl
from contextlib import contextmanager

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectionError
from django.conf import settings

from .models import SendingServer

TIMEOUT = 15


class SendError(Exception):
    """`kind` decides what a campaign does next:

    address  this person cannot be reached; go on with the others
    later    try this person again later
    busy     nobody gets through just now; wait, then try everyone again
    server   nobody will get through until someone fixes it; stop
    unsure   the connection broke after the email was handed over. It may have arrived, so
             it is never sent again.
    """

    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind


@contextmanager
def connect(server):
    """Gives send(raw, from_email, to, return_path) -> the service's own id."""
    if server.kind == SendingServer.Kind.SES:
        yield _ses_sender(server)
        return
    connection = _smtp_connect(server)

    def send(*args):
        try:
            return _smtp_send(connection, *args)
        except SendError as error:
            if error.kind in ("address", "later"):
                _reset(connection)
            raise

    try:
        yield send
    finally:
        try:
            connection.quit()
        except (smtplib.SMTPException, OSError):
            connection.close()


# --- SMTP -------------------------------------------------------------------


def _smtp_connect(server):
    connection = None
    name = settings.MAIL_HOSTNAME  # left out, Python looks it up each time, which can take seconds
    try:
        context = ssl.create_default_context()
        if server.security == server.Security.TLS:
            connection = smtplib.SMTP_SSL(
                server.host, server.port, timeout=TIMEOUT, context=context, local_hostname=name
            )
        else:
            connection = smtplib.SMTP(
                server.host, server.port, timeout=TIMEOUT, local_hostname=name
            )
            if server.security == server.Security.STARTTLS:
                connection.starttls(context=context)
        if server.username:
            connection.login(server.username, server.password)
    except smtplib.SMTPAuthenticationError:
        _close(connection)
        raise SendError("server", "The mail server refused the username or password.") from None
    except ssl.SSLError:
        _close(connection)
        raise SendError("server", "A secure connection to the mail server failed.") from None
    except (smtplib.SMTPException, OSError) as error:
        _close(connection)
        raise SendError("busy", f"The mail server could not be reached: {error}"[:300]) from error
    return connection


def _reset(connection):
    """After a refusal, so the next email starts clean. A dead line shows up on its own."""
    try:
        connection.rset()
    except (smtplib.SMTPException, OSError):
        pass


def _close(connection):
    if connection is not None:
        connection.close()


def _smtp_send(connection, raw, from_email, to, return_path):
    """The steps one by one, because what a fault means depends on how far we got."""
    try:
        connection.ehlo_or_helo_if_needed()
        size = [f"size={len(raw)}"] if connection.has_extn("size") else []
        _expect(connection.mail(return_path or from_email, size), "server", "busy")
        _expect(connection.rcpt(to), "address")
    except (smtplib.SMTPException, OSError) as error:
        raise SendError("busy", f"The connection was lost: {error}"[:300]) from error
    try:
        _expect(connection.data(raw), "server")
    except smtplib.SMTPDataError as error:  # refused before the content was sent
        _expect((error.smtp_code, error.smtp_error), "server")
    except (smtplib.SMTPException, OSError) as error:
        raise SendError("unsure", "The connection was lost while sending.") from error
    return ""


def _expect(answer, refused, delayed="later"):
    """Raise unless the server said yes. `refused` is what a final no means at this step, and
    `delayed` what a "not now" means."""
    code, reply = answer
    if 200 <= code < 300:
        return
    kind = "busy" if code == 421 else delayed if code < 500 else refused
    raise SendError(kind, _reply(code, reply))


def _reply(code, reply):
    text = reply.decode("utf-8", "replace") if isinstance(reply, bytes) else str(reply)
    return f"The mail server answered {code}: {text}"[:300]


# --- Amazon SES -------------------------------------------------------------


def ses_client(server):
    # No automatic retries: a repeat after a lost answer would send the email twice.
    return boto3.client(
        "sesv2",
        region_name=server.region,
        aws_access_key_id=server.access_key,
        aws_secret_access_key=server.secret_key,
        config=Config(
            connect_timeout=TIMEOUT, read_timeout=TIMEOUT, retries={"total_max_attempts": 1}
        ),
    )


def _ses_sender(server):
    client = ses_client(server)

    def send(raw, from_email, to, return_path):
        try:
            answer = client.send_email(
                **_ses_labels(server, raw),
                FromEmailAddress=from_email,
                Destination={"ToAddresses": [to]},
                Content={"Raw": {"Data": raw}},
            )
        except ClientError as error:
            raise ses_error(error) from error
        except ConnectionError as error:
            raise SendError("busy", f"Amazon SES could not be reached: {error}"[:300]) from error
        except BotoCoreError as error:  # it may have read the email before going quiet
            raise SendError("unsure", f"Amazon SES did not answer: {error}"[:300]) from error
        return answer["MessageId"]

    return send


def _ses_labels(server, raw):
    """SES replaces our Message-ID, so what we put in it travels as a tag as well."""
    if not server.configuration_set:
        return {}
    ref = re.search(rb"^Message-ID: <r\.(\d+-m?[0-9a-f]+)\.([\w-]+)@", raw, re.MULTILINE)
    tags = [{"Name": "ref", "Value": f"{ref[1].decode()}_{ref[2].decode()}"}] if ref else []
    return {"ConfigurationSetName": server.configuration_set, "EmailTags": tags}


def ses_error(error):
    code = error.response["Error"].get("Code", "")
    text = f"Amazon SES: {error.response['Error'].get('Message') or code}"[:300]
    if code in ("TooManyRequestsException", "LimitExceededException", "InternalServiceError"):
        return SendError("busy", text)
    if code == "BadRequestException":
        return SendError("address", text)
    return SendError("server", text)


def register_with_ses(domain):
    """Give SES the domain with our own signing key, so companies add the same kind of DNS
    records whichever service is used. Returns True once SES accepts it for sending."""
    client = ses_client(domain.server)
    body = "".join(domain.private_key.strip().splitlines()[1:-1])
    signing = {"DomainSigningSelector": domain.selector, "DomainSigningPrivateKey": body}
    try:
        try:
            client.create_email_identity(EmailIdentity=domain.name, DkimSigningAttributes=signing)
        except client.exceptions.AlreadyExistsException:
            client.put_email_identity_dkim_signing_attributes(
                EmailIdentity=domain.name,
                SigningAttributesOrigin="EXTERNAL",
                SigningAttributes=signing,
            )
        client.put_email_identity_mail_from_attributes(
            EmailIdentity=domain.name,
            MailFromDomain=domain.return_domain,
            BehaviorOnMxFailure="USE_DEFAULT_VALUE",
        )
        return ses_accepts(domain, client)
    except ClientError as error:
        raise ses_error(error) from error
    except BotoCoreError as error:
        raise SendError("later", f"Amazon SES did not answer: {error}"[:300]) from error


def ses_accepts(domain, client=None):
    client = client or ses_client(domain.server)
    try:
        answer = client.get_email_identity(EmailIdentity=domain.name)
    except ClientError as error:
        raise ses_error(error) from error
    except BotoCoreError as error:
        raise SendError("later", f"Amazon SES did not answer: {error}"[:300]) from error
    return bool(answer.get("VerifiedForSendingStatus"))


def forget_at_ses(domain):
    try:
        ses_client(domain.server).delete_email_identity(EmailIdentity=domain.name)
    except (ClientError, BotoCoreError):
        pass  # the domain is unusable here either way
