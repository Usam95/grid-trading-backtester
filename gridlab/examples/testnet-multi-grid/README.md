# Offline Spot Testnet configuration example

These are synthetic V9 inputs. From the repository root with the development environment installed, inspect the effective configuration offline.

```powershell
python -m gridlab.runtime.testnet_application config --manifest-file gridlab/examples/testnet-multi-grid/account.example.json
```

The command resolves both grid profiles and prints their effective identities and the account manifest identity. It exits before credential resolution or database initialization. The account declares 150 USDT, with 60 assigned to ETH, 75 to BTC and 15 unallocated. The fee reserves are included in each allocation. The independent BUY principals of 10 and 12.50 USDT fit individually under the shared 20 USDT cap. Both together exceed it.

Copy all three files together to try an edit. Change the ETH level count from three to four and inspect the output again. The ETH profile digest and account manifest digest change while the BTC profile digest stays the same.
