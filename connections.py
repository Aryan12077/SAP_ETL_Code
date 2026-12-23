import os
import platform
import logging

# 1. CRITICAL FIX: Load the .env file BEFORE anything else happens
# This ensures os.getenv("RFC_SDK_PATH") actually returns the string instead of None
from dotenv import load_dotenv
load_dotenv()

logger = logging.getLogger(__name__)

# -------------------------------------------------------------------------
# 1. DLL Registration for Windows (Mirroring your original working script)
# -------------------------------------------------------------------------
def _register_windows_dlls():
    if platform.system() == "Windows":
        
        # A. Register SAP NW RFC SDK DLLs
        rfc_sdk_path = os.getenv("RFC_SDK_PATH")
        if rfc_sdk_path and os.path.exists(rfc_sdk_path):
            try:
                # 1. Tells Python 3.8+ where to find the primary sapnwrfc.dll
                os.add_dll_directory(rfc_sdk_path)
                
                # 2. Tells the SAP C++ library where to find its ICU DLLs (Fixes the ICU error!)
                os.environ["PATH"] = rfc_sdk_path + os.pathsep + os.environ.get("PATH", "")
            except Exception as e:
                logger.error(f"Failed to register SAP RFC SDK DLL path: {e}")
        else:
            logger.warning(f"SAP RFC SDK path not found or missing from env: {rfc_sdk_path}")

        # B. Register PostgreSQL libpq DLLs
        pg_bin_path = os.getenv("PG_BIN_PATH", r"C:\Program Files\PostgreSQL\18\bin")
        if pg_bin_path and os.path.exists(pg_bin_path):
            try:
                os.add_dll_directory(pg_bin_path)
            except Exception as e:
                logger.error(f"Failed to register PostgreSQL DLL path: {e}")
                
        # C. Fallback to current working directory
        try:
            os.add_dll_directory(os.getcwd())
        except Exception:
            pass

# Execute DLL registration immediately upon module load
_register_windows_dlls()


# -------------------------------------------------------------------------
# 2. Library Imports (Now safe to import after DLLs are registered)
# -------------------------------------------------------------------------
try:
    import pyrfc
    import psycopg2
except ImportError as e:
    logger.critical(f"Library import failed. Check DLL registration. Error: {e}")
    raise


# -------------------------------------------------------------------------
# 3. Connection Factories
# -------------------------------------------------------------------------
def get_postgres_connection():
    try:
        conn = psycopg2.connect(
            host=os.getenv("PG_HOST"),
            port=os.getenv("PG_PORT", "5432"),
            dbname=os.getenv("PG_DATABASE"),
            user=os.getenv("PG_USER"),
            password=os.getenv("PG_PASSWORD")
        )
        conn.autocommit = False 
        return conn
    except psycopg2.Error as e:
        logger.error(f"PostgreSQL connection failed: {e}")
        raise

def get_postgres_schema(system="ECC"):
    system = system.upper()
    if system == "ECC":
        return os.getenv("STAGING_SCHEMA_ECC", "sap_stg_ecc")
    elif system == "HANA":
        return os.getenv("STAGING_SCHEMA_HANA", "sap_stg_hana")
    elif system == "UPS":
        return os.getenv("STAGING_SCHEMA_UPS", "sap_stg_ups")
    else:
        raise ValueError(f"Unsupported SAP system target: {system}. Use 'ECC', 'HANA' or 'UPS'.")

# .env variable names per SAP system: (router, user, password, ashost, sysnr, client, lang)
_SAP_ENV = {
    "ECC":  ("SAP_ROUTER",  "SAP_USER",  "SAP_PASSWORD", "SAP_ASHOST",  "SAP_SYSNR",  "SAP_CLIENT",  "SAP_LANG"),
    "HANA": ("HANA_ROUTER", "HANA_USER", "HANA_PASSWD",  "HANA_ASHOST", "HANA_SYSNR", "HANA_CLIENT", "HANA_LANG"),
    "UPS":  ("UPS_ROUTER",  "UPS_USER",  "UPS_PASSWD",   "UPS_ASHOST",  "UPS_SYSNR",  "UPS_CLIENT",  "UPS_LANG"),
}


def get_sap_params(system="ECC"):
    """pyrfc connection parameters for one SAP system, read from .env (None / empty values dropped)."""
    system = system.upper()
    if system not in _SAP_ENV:
        raise ValueError(f"Unsupported SAP system target: {system}. Use 'ECC', 'HANA' or 'UPS'.")
    router, user, passwd, ashost, sysnr, client, lang = _SAP_ENV[system]
    params = {
        "saprouter": os.getenv(router),
        "user": os.getenv(user),
        "passwd": os.getenv(passwd),
        "ashost": os.getenv(ashost),
        "sysnr": os.getenv(sysnr),
        "client": os.getenv(client),
        "lang": os.getenv(lang, "EN"),
    }
    return {k: str(v).strip() for k, v in params.items() if v is not None and str(v).strip()}


def missing_sap_params(system="ECC"):
    """Names of the required .env variables that are not set for this system."""
    router, user, passwd, ashost, sysnr, client, lang = _SAP_ENV[system.upper()]
    return [n for n in (ashost, sysnr, client, user, passwd) if not (os.getenv(n) or "").strip()]


def get_sap_connection(system="ECC"):
    system = system.upper()
    try:
        connection_params = get_sap_params(system)
        conn = pyrfc.Connection(**connection_params)
        return conn
        
    except pyrfc.CommunicationError as e:
        logger.error(f"SAP {system} Communication Error: {e}")
        raise
    except pyrfc.LogonError as e:
        logger.error(f"SAP {system} Logon Error: {e}")
        raise
    except Exception as e:
        logger.error(f"Failed to initialize SAP {system} connection: {e}")
        raise