"""Historical native Mono receipts, kept outside the producer's source digest.

These exact definitions are for inspection only. New builds and cache lookups
always use the current native_construction().
"""

HISTORICAL_CONSTRUCTIONS = (
    # f5e66d7, before separating current Mono qualification from exact replay.
    "3134310d3182cdb6c2bc9329196b5b70b3de323d2487ab8a5c3160cfbc82d817",
    "f18ce90f403a1711dca77876d69b6e5e6a21ba6a5ef64a9ca968c71fa52e6174",
    "c1507fbdf5cd2c5d9118f23e99dd9af5c2acca4b345c64e807a9a355e0959ce0",
    "ac1a8b8bc66772f1f2c87ab89aae74c57bebb3e6fc9cfcac529c5418e48184d3",
    # 2e0021e, before reusing the native definition during provisioning.
    "49fffe1e296445b0acccd0e81b1de6dcdc8b4142c8e27e5d1591dd4eb6cb5f0a",
    "aff6b3c58961d029a121aa091a74bc1852f5edb3aff4f67493ca4d565859ea36",
    "78fcdf98b455677723351823ad04ef13719c038742e33e8c2561927fce281dd3",
    "1516dc2f5b4aa1500e54c6025ebf6a47f730a6fe2da9f4b860e9868931ad2f17",
    # 29d87b1, before consolidating Chocolatey source extraction.
    "534abea0d575dd47c9f1203696316a156f913b92632c08988ae81d5ceab20b2a",
    "5d5754a53074a72cf95a46f5027fb1a5483a9ca09b2541267ef52b0e8af4ab34",
    "42425e19b11706b45a46e321474b46b29a6b5f4ca60febdd7828479f3e69be7c",
    "8cdd00896a731ae01e79ddbcb05920a6f6ff14bfe81a8f8a4786c6fec7d0a59f",
    # 6fd67a4, before moving historical receipts out of the producer.
    "428b7dc89029b1790df889dc893b8f4038e45d7d2b4132c33ede70d2bf738f7e",
    "fc182d2e84c3de8c817e188ed4dd7374313a8298e424f717b9550d3809b72a27",
    "46158dde59ccad0b1dd79eb2a756c60534b23dec913d4703632b59b2002a7846",
    "482bd48c3a3bdfb282130d18a5e0e43476397c9bb86f564d3605a13b09e06d76",
    # 2f03f10, before native plan and feed consolidation.
    "866c33acf1b42fccb75a58fdbb13b999c9c743080cb9098022660614bb8f3cbd",
    "7dcf89307fbcac1190b8a738e048403ab6d6cb258ca40d32d14176cdeab0eeb5",
    "a9a234e5960779da893e2748e5ebb5379439dc33efb401177a812b16a36fd733",
    "ab52ae5ebde04c53c47c6709f1c4e31858fb49d502645155eb8d54ec69af4690",
    # ccb70c8, before sharing native readiness and operation compilation.
    "634b112a31411cd85ac8af741195ffce46a69751e8e7a7880dbb32b440bc5350",
    "c4addb94e93b9b84dce8a89e39674089df4745ac703db8b495c13276f80934dd",
    "97392e4bf546200bab23a7101cf1af696ed226338ca14537aecdcc06e8c052e4",
    "c684ad580b9b9b459c83cbc9f547bbcab8b517a221606841dcc12fb04c6c817c",
    # 1191f21, before native Chocolatey rendering was consolidated.
    "4da32dbfe4520130eb3e38745efc4ea51bbc4941b33656654717f559b116c49f",
    "1d9098ad2782c3fd046e23f3cff944230210f383e96e5728df7266289dce97d6",
    "a3cf9ec7763c5ecdc082a37257679e097a4019eec0f49b6b3773ee15ff2b7ac9",
    "0d28016c536fac48395dbc1bc02318e29e85678a55af9f86871167fdf539a4e6",
    # 2f90717, before container preflight and root-build consolidation.
    "ccbfda1f2818f8400b9974f322c42b4312a86ab04d58139e53f8b5094e229f02",
    "1e20aec16cf2ba58283af3aaf86a1a3c69db5c76ef7d69a2f27e7ac00e8a16a9",
    "6a92121a827f8e5776cf1b53001282e40f84420d650709b70827713d7da55919",
    "99a60a82dc2b32a402dfeb2e5cbf9f806c3b661537d884da76d7e098406ee6a6",
    # 89f9915, before installer preflight and ledger validation changes.
    "f7e3a719e32d250f7bb75b81621bf22a3a0fd01ca796ebf1fd347020e7735cee",
    "61434ab1c13e48e9ee32d6d9a1679777b6bf40df96aaf94abfcab59a036f7b2c",
    "7d7cdefd63004434951e47a0afb565a87548fad6d28577172bc3c4a059bb96b4",
    "73e5b862dd0f02a4480203aa3230e939c84c10285a49d2eb0e4e2948ff2778b8",
    # 4e5171b, before removing the separate replay builder.
    "9fe196c064b3e07252494d3500d83685867f4f9cd9c7f0f9f56ffdb1f5b40479",
    "65879f7634cb3571a630d63538e9b3cfccd7d9ab9d08462150ea56d2d4fdd5c5",
    "6a0e4e6802842f256018048e90af52f341948c38cbfaf03ca2b894bb4639899b",
    "08c853f038e72a58c4ff945bed2a7510489efcb620f3ab8f0de05443c9ff0b89",
    # e443f11, before diagnostic and preflight changes to hashed modules.
    "f1bf37930a2c6d2d3cfe243beb15508608bec2e20c56f3a222524b4c80c96fd8",
    "2c6e38e5d37f5352548d8ebd1c75efeb1117755ead40b69a22fa0c07238a198a",
    "38ea798705ffee6663258872ffd1717de970dcef852b046d0884efe72c26ad80",
    "ec13d3858244891833fbe6b417ac8764c78984512f128722d99baf8a94f5de72",
    # Last qualified pre-consolidation builds at 0eaac24.
    "498d34e1493cb44b3a5958f21aecd65d57580c0dc78a68c86de1f61b9d41da85",
    "e02f598309dc08053ed4065e8ef1d42260f7f70c2c7d28163c6c25803a99b44f",
    "e9cb8eb67f37d7d3655f6a61cb166a55ab8494aaf6a3308d212b85811cdf7644",
    "d217c7adc836fe6930435049a3362407d0aadc1374a8f3186a3349618f6c88f5",
    "d66ef8e5a303acec4686d3864aee3af19320ce8dba2a77cda2188aca60b003e8",
    "4136a9b6239af99a7c27fb4e1cea7925b8e9d7250a592ca07ff9d9d4e5eece7e",
    "39249bd9d96ffdd03d64a4266dfb580bb15871a81d1e1553b2a4bfbf12aa3793",
    "902737bd233bcbd3b975246e79e2275866d10562700fd155d4c8562afb408b00",
)
