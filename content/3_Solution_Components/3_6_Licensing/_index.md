---
title: "Licensing"
chapter: false
menuTitle: "Licensing"
weight: 36
---

## Use PAYG

`license_type = "payg"` is the setting that works. The AMI is looked up by version against the AMI name
(`FortiGate-VM64-AWSONDEMAND build*(<fortios_version>*)*` for PAYG, `FortiGate-VM64-AWS build*(...)*` for BYOL and FortiFlex).

| Mode | Result on FortiOS 8.0.1 (build 0245) |
|---|---|
| PAYG | License Status: Valid straight away |
| BYOL | License Status: Pending; the update daemon logged `SETUP failed` |
| FortiFlex | Same as BYOL |

## FortiManager and FortiAnalyzer

FortiManager and FortiAnalyzer each have their own license type, separate from the FortiGates' `license_type`:
`fortimanager_license_type` and `fortianalyzer_license_type` (`payg`, `byol` or `fortiflex`, default `byol`). Their AMI names use the same
convention as the FortiGates:

| License type | AMI name | What it uses |
|---|---|---|
| `payg` | `FortiManager-VM64-AWSONDEMAND build... (<version>) GA-prod-...` (and the same for FortiAnalyzer) | nothing; the other two settings are ignored |
| `byol` | `FortiManager-VM64-AWS build... (<version>) GA` | the `.lic` file (`fortimanager_license_file`, `fortianalyzer_license_file`), attached to the boot config |
| `fortiflex` | the same BYOL image | the token (`fortimanager_fortiflex_token`, `fortianalyzer_fortiflex_token`), passed in user-data as `LICENSE-TOKEN:` and applied at boot |

So the products can differ, for example PAYG FortiGates with a BYOL FortiManager. Without a license the BYOL images start in the unlicensed
trial state. The FortiFlex token path for these two is **unverified on a unit**.

## What the failure looked like

On all four BYOL units the license stayed `Pending` and the GUI showed "license is being validated by FortiGuard":

```
get system status | grep -i License
License Status: Pending
License Status: Low-Encryption(LENC)

diagnose test update info
do_setup[341]-Starting SETUP
do_setup[345]-SETUP failed
```

The update debug showed a very short server reply (`data_len=24 ... no res header`) rather than a timeout, so the
connection was reaching a server. FortiCare showed the serial as valid, registered and unexpired. FortiFlex tokens failed the
same way. `LENC` is a property of the FortiCare license, not a failure symptom.

{{% notice info %}}
The cause was not established. It may be on the Fortinet side or specific to that build. A Fortinet support case would need
the serial numbers and the update debug output. PAYG avoids the licensing step and was used instead.
{{% /notice %}}

## While the license is Pending

The **GUI will not load** during that state. TCP to port 443 connects, but the unit sends no TLS reply. This looked like a
networking fault on the management port and was not: with PAYG, the same GUI answered with HTTP 200 on all four units.

## Other options

BYOL and FortiFlex code paths remain in the Terraform (S3 bootstrap of `.lic` files, FortiFlex tokens in user-data). They are not
known to work with this build.

FortiFlex tokens are single use. `scripts/refresh_fortiflex_tokens.py` at the repository root regenerates them and writes them into
`terraform.tfvars` before an apply; it also stops the entitlements after a destroy. The FortiFlex result above predates passing
the FortiGate token in user-data, which is **unverified on 8.0.1**.
