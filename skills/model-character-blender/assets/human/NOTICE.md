# Human starter assets

The offline starter.npz contains derived geometry, UVs, expression and proportion deltas, joint locations and skin weights. These data come from the [MakeHuman community MPFB assets](https://github.com/makehumancommunity/mpfb2/tree/30c159e4632ce72a6c0c6ec9650987cf432608cc/src/mpfb/data), revision 30c159e4632ce72a6c0c6ec9650987cf432608cc. The MakeHuman Team released the assets under [CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/). See [section C of the upstream license](https://github.com/makehumancommunity/mpfb2/blob/30c159e4632ce72a6c0c6ec9650987cf432608cc/LICENSE.md). The archive contains no add-on program code.

The conversion keeps visible skin, hands, oral control surfaces and the clothing proxy. It averages the three donor families equally, samples adult proportion targets, transforms axes and packs numerical arrays. The two eye joints and control names are specific to this starter. In the repository, tools/human_sources.json records the required upstream files and SHA-256 hashes. To reproduce the archive, install NumPy and run the command below from the repository root with a local checkout of that upstream revision. Choose a new output filename. Compare arrays by name and value since ZIP headers can vary.

```sh
python tools/build_human_data.py /path/to/mpfb2/src/mpfb/data rebuilt.npz
```

The project MIT license covers the new scripts and documentation. Keep this asset notice with the data.
