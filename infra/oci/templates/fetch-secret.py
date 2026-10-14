#!/usr/bin/env python3
"""Instance Principal로 역할별 Vault JSON을 가져온다. 비밀값은 출력하지 않는다."""
import base64
import json
import os
from pathlib import Path

import oci

root = Path('/opt/photoguard')
node = json.loads((root / 'node.json').read_text())
signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
client = oci.secrets.SecretsClient({'region': node['region']}, signer=signer,
                                   retry_strategy=oci.retry.DEFAULT_RETRY_STRATEGY)
bundle = client.get_secret_bundle(node['secret_id'], stage='CURRENT').data
env = json.loads(base64.b64decode(bundle.secret_bundle_content.content))
env['PRIVATE_IP'] = node['private_ip']
if any(not isinstance(v, str) or '\n' in v or '\r' in v for v in env.values()):
    raise SystemExit('invalid secret format')
os.umask(0o077)
temp = root / '.env.new'
temp.write_text(''.join(f'{key}={value}\n' for key, value in env.items()))
os.replace(temp, root / '.env')
