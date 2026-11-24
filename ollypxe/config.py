"""Process-wide settings shared by the OllyPXE modules."""
import os

HOST = os.getenv('OLLY_PXE_HOST', '192.0.2.53')
PORT = int(os.getenv('OLLY_PXE_PORT', '16001'))
