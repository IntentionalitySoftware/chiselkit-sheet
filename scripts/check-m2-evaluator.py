#!/usr/bin/env python3
"""Compare the fork's evaluator sources directly with the SHA-locked oracle."""

import difflib
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "oracle/ironcalc-upstream/base/src"
FORK = ROOT / "crates/engine-base/src"
RANDOM = Path("functions/math_and_trigonometry/random.rs")
EVALUATION = Path("evaluation.rs")
M5_EVAL_1 = ROOT / "scripts/m5-eval-1.patch"
# DAV-25 PR 4 (chiselkit-sheet#25, design section 3.10): the partial-pass entry (evaluate_partial, the
# out-of-line clean-read check reads_as_stored, compiled into the tier builds only, and the accessors).
# Fixture regenerated from pristine 0a82ea22... at n=1 (re-made on chiselkit-sheet#30's restart fix, CHIS-232); partial_pass_controls() binds the real bytes.
M5_EVAL_1_SHA256 = "3aafbf8c6b01aadc26fc5dc3340cfbf7d43d03df4101d6c58235a12bc419f387"
PATCHED_EVALUATION_SHA256 = "985004e76fa28658bda43c8d9e71f13e0ecec2ba55b9df6062456aee6aadb5b2"
PRISTINE_EVALUATION_SHA256 = "0a82ea22731c44cb648da8b567260e4f74c5312a108a766b16a53f3c4875e78e"
LOOKUP = Path("functions/lookup_and_reference/mod.rs")
STRINGIFY = Path("expressions/parser/stringify.rs")
M8_PATCHES: dict[Path, tuple[str, str]] = {
    STRINGIFY: ("54f74edb601b46d811624bec3d7ba4bcc18da86644c037feadb2af2ff832164b",
                "b8fa7d9c17d26ed8b32d6f9fe3d60370b93a6605d846328c0081108617ab3357"),
    LOOKUP: ("d4cb625745ac04cb3a5cca8ce4faf143d9e39e77f4e32817713749cb581487c4",
             "440081bed34a714bf5d24077df8cd305aee4bc836f94ce3d493947574767e40d"),
}
# M9 (docs/contracts/m9.md): reviewed hardening patches. The builder proposes
# each path with its full pristine and patched SHA-256; the gatekeeper reviews
# the diff and pins the pair here. A pin replaces any earlier rule for its path.
M9_PATCHES: dict[Path, tuple[str, str]] = {
    Path("arithmetic.rs"): ("14ba55f34b7c904e6532f252fe6b47aa8bfb206b7877da9ca5f9883682836de1",
        "71193be7cc94bc553291b086ea85fe3ae994b88dc3d1c3ed583feb6b42d651f6"),
    Path("cast.rs"): ("682a9a2331dcffc7b7c6fb28626da5336bd82bb7108ed352c469db54080b9da2",
        "b1aca77c7a25613ef9316099d946ca3fb3052e50f6fb15d1099da5024b8c08be"),
    Path("expressions/parser/static_analysis.rs"): ("c03879818d4dfc10e12de302ef633ab34f36d449682f9b3900691c8409c006de",
        "bcd71b1718b594c7a3385f3c7e3d904faf40dc6a12fd892ef23cc264b8519607"),
    Path("formatter/dates.rs"): ("2525470f61789498d64e9f47c673c734f65abcb505d25245d997436b269f9b31",
        "ba36233d563c218a0ee4710bf5caa8cbe353c6268af8618dad0376d6d52c4a1c"),
    Path("functions/database.rs"): ("7e942d5d49c10c399f1e95686894699685f90c2a83264d59fd55cac6eb8f169b",
        "7e706569f2139d78a47935444f479be702e20240bc27159e50c478e915c0fbdf"),
    Path("functions/date_and_time.rs"): ("94207ec23b655f2ca6f35fc1a18da2e835b41569a499986a9c74302740682aac",
        "85933a676494541cce6e4bb1df08d287234bfd16243cff68b793d9d2e5a7cffd"),
    Path("functions/engineering/bessel.rs"): ("90a15f134001919826a66da4ab96f40a6076e91b864135fa60834df09570e207",
        "d526c191fe4da6ded9f8790f9646fcfc0105d080b8c9a49f0e2ceed8d92a2dac"),
    Path("functions/engineering/bit_operations.rs"): ("c74d67d6cb22dd4af485cd5c539f4dd5d561d616a4b115578ed487d6a64a686d",
        "df508a4d55f2c173fe03644dc883782b3a2b18ba6bdfa8da2948a764b298908c"),
    Path("functions/engineering/complex.rs"): ("ebacdeb609c911cb6f635cef753a46a772c084cc66292ed1c68cdb41d01bb591",
        "00586f171a8f53cb16081522f8b4511aabe735d2827b38e059e9a5af0f08ee4a"),
    Path("functions/engineering/convert.rs"): ("1c9b43f263237c94eec085e64712816cee71a1b4f7aad65d6310695ff78a50da",
        "c65947eac686ba564df7075c6996960842acccbe5bf9c66581a672f7c4951fd0"),
    Path("functions/engineering/misc.rs"): ("51ab50a845216f1ad3079edac6584cb85c0a6325a4f9aa08e3042a947e7f470b",
        "9f079b70fd28124dab2e118e1fff8191918cd1e4981f64843aaa840faff72ab2"),
    Path("functions/engineering/number_basis.rs"): ("f079e500c9b3361af83e2476597c5ccb3fbe096ed7ab8bc679fe73700a9b2f2e",
        "8a3136901985dda42ac66d9b04b29f684cf12082f84b97f986824f9e828dff19"),
    Path("functions/financial/accrint.rs"): ("f90f801649783f2e9f6ac5c451300ed82641a75b4d0f3d96afa53d34ff1dc349",
        "5512fab32d280aba466229830918b4b829b09b95b933979340622b7b8ea3e214"),
    Path("functions/financial/calendar.rs"): ("b39897b2efc6936d508f3e5949e0fe22a408edd84c3f55b2b807a2bbd03f45ae",
        "c1d7253bb7489f99dccee66965fc1ce67577b0b13f2c15f9025a3cbcc62624e0"),
    Path("functions/financial/financial_bonds.rs"): ("2b5e6e7f85b236d31a3c6ed6a0c613e4f780516d2f65560616b2a5d57b1fb0da",
        "ac2a140ffa519753ae4ed44bde95d9fb1ab6ad48b56ce2a05e80f63f85757bc8"),
    Path("functions/financial/financial_depreciation.rs"): ("feef7af5603b959c2ac3ca95614f182191db992fa343b2a48c20c1fcd46c74d4",
        "ef90c1500147e298773ae4ab8d22f1d9328179cbbd5c0708a994cfa4f0908b18"),
    Path("functions/financial/mod.rs"): ("82673465d90fd1933138cac0dcbbd43f4fc41beeb6f1979e083641f6aa51493a",
        "400c498d65ffbd045f0eda998dd7d76295b78362b3b13180051ccc088624fccb"),
    Path("functions/information/isomitted.rs"): ("eea5bc4bdf896e5002be7739fd9d7194077e8117fc8d3216703ff950a9d782ec",
        "8d26359f6f24eb698918f164c31323ea236ac8c90759e9f37f8c3af82352e7fd"),
    Path("functions/information/mod.rs"): ("b9cc8f12f833d43e487f50ee5f311e218236ce25f7820d4c35a54a822da805f2",
        "53ead8c08a7309930b4e62b7c7c2d1787b95c8496c6a3a0a3eb8a2bb83500a36"),
    Path("functions/logical/and_or_xor_not.rs"): ("a2f968bacffd86d7ed93e31e9f7e7b719a4ba60a922563341412ef2c609e3eec",
        "605504cf83f1e47fb8f59a8614126b2c79900410817209fbb84023aba9a82f58"),
    Path("functions/logical/bycol_byrow.rs"): ("9c275b705762ec3b63df9da49bcebe39baa42ab332e5306a1479513ae09d2084",
        "8d5eec06a02015809961ae25ab4bad9643e5aa275a98f61845f267d903e0cfb5"),
    Path("functions/logical/lambda.rs"): ("4b429e31e86408e4cfc83ec88ef6cc13f40cf693b678554fa173e99b62c1bb0f",
        "28854e32af5a4132f12fbdd16616c2ee02442be225f987b553effb7811ae4660"),
    Path("functions/logical/let.rs"): ("b2eb59a0027057edd13f9f50abc28698bd52858eb98322b9fc1902c3c031344e",
        "7ee38f0b69a62756814b4a5ae0778bbfb7645d36f919ef4a8f4405ea3cd5eeb6"),
    Path("functions/logical/map_reduce.rs"): ("d420c6f7e687b855662d06a28dae747395d08dc33817270499873389caa14146",
        "80bc0482e8890e7fb48355a471c6a7582c76ef32002fd056a8ffeda4bd74a538"),
    Path("functions/logical/mod.rs"): ("d6f37702414acf10e3071d352b55bbd55eb0fe9b54c512d24db26a8b0c0a32f5",
        "2d5dbbd2f86255253d9b59d5f4c9da00dcb9a9ed252d156e79899f83f343330f"),
    Path("functions/logical/scan.rs"): ("d52649123a09b445edf13d799c36fb836514da34d391c23368f60cdb4a4f54ab",
        "bf82d24dc6fe6b0c34a70f665e8eccf98a933e3b75ba1f2b81998119bb5c9edc"),
    Path("functions/logical/switch.rs"): ("f181353c0d01f266d0ebe59c1188d5e70d2f53728256209da6d659a6202be685",
        "0c0499234b936063308c0e69453ce0dfc9dd8a93a4b6e49c9cb1430821a85c63"),
    Path("functions/lookup_and_reference/address_areas.rs"): ("feef3928aee883e7b04694a9f4a8eeeae46a16a2c0b6614ae65b9d934019655c",
        "a9ec7816d6e348b840b83ccc00dc7898f1052e16723c5cc95bcdf53425225d29"),
    Path("functions/lookup_and_reference/choosecols_chooserows.rs"): ("9838960a7427947b816d07610b1ce6a8f2cd45f2f402b4e6c7fb4dff4d674527",
        "08fe46b89f430ed4ae9320b8e5de1332698967521463a227725b8fe93e5837e7"),
    Path("functions/lookup_and_reference/drop_take.rs"): ("a6d664226c33e83e34cc28bd75438401a38eaef6c8892903b7c7d07c7dc09922",
        "472893f6bfe5b47653a8af12ac0296c60920b14091de9d76b842b9662a6ee3e8"),
    Path("functions/lookup_and_reference/expand.rs"): ("4a9ebaa22b03ff567654bd8ff519f345cb0e8d6d5e9b85fd5996005d3baf70da",
        "e1668d0519381e754413fe7456637080a3599077d774522a0a92d59ef5939e66"),
    Path("functions/lookup_and_reference/hstack_vstack.rs"): ("3a5c968e323940a4941d32ceb4aa3ac867e413e02f29a875694405ab943950ba",
        "b403fd2b8d95e5c2957ee2d0c4d2740a457b9e53fb2fbfb66b57182259db9c0f"),
    Path("functions/lookup_and_reference/mod.rs"): ("d4cb625745ac04cb3a5cca8ce4faf143d9e39e77f4e32817713749cb581487c4",
        "ecd99c1cd412143a89262f0a31c1ceb836e62e6a3ab502c64bfd3361c0404329"),
    Path("functions/lookup_and_reference/tocol_torow.rs"): ("3409ec62d7de2a8a1a7a2957c4d9c0759a3e7164418c56d7317652283a4b592a",
        "b8ebd70cb40c83815fa9074b0640a2b6456d76669cc5d0695363fcbd4495af74"),
    Path("functions/lookup_and_reference/transpose.rs"): ("4cb0139d1046296ed2ed09caca449416acdfdb4ee77d85eb8d5d0c142ff70cb7",
        "e0fbbe9a89db1d2eceeb34ddc2fabc6435a9b03d2c5d24b867e6ec344285e593"),
    Path("functions/lookup_and_reference/trimrange.rs"): ("06f0e4cf00399eb70fe36512cf9cd1587b3487175182ff6178acd33b0658dc63",
        "9188ebb13e838e54de97383c559ad52d4e32a6f8fdc36735c3a9f73b2765a0e7"),
    Path("functions/lookup_and_reference/wrapcols_wraprows.rs"): ("5f6e095189be6593d36b8703813cd1cd20e853965310186147af158f64daf587",
        "c2de084cff6de8ba5996361653071c1e67706431e6090d443890d53d8a840e38"),
    Path("functions/lookup_and_reference/xmatch.rs"): ("ff5d560c71359c0bb506365674d807ecf2bd0b1980124eb252f38511edb242c1",
        "8f911f5e0ef71a1f2335354642d0f60d6b23a072d8312a8c5c09e1d24fc47129"),
    Path("functions/macros.rs"): ("9349480afe9317ae7d3a61a644ad99429210f18f3f0a0a2415d4703be8ccf65b",
        "796284f7e5a70ae263643bed663e718c29934ee6cb042a59095e1ae69fab8acf"),
    Path("functions/math_and_trigonometry/arabic_roman.rs"): ("b6e18624fb4eac0a0cecba8faec611d6c5ad638e25767ca65b98e8744c65cc0a",
        "a931fdc3149da0051687302eca763d5b93ef8c7004860a35ed58b6107d268305"),
    Path("functions/math_and_trigonometry/array_size.rs"): ("c6bb97c172b4f014836dd9529e1453c80a8bfe039dd4d1dfcf8f65f38ee622da",
        "88e4c4f5474d301eb6d40d3e3a7c687f6922cf44800704d89043c5b04f1683c8"),
    Path("functions/math_and_trigonometry/gcd_lcm.rs"): ("01cdaed671ec2c65aecad33c7871daefb820ff30f491b4c06082ae0c0ff9ed1f",
        "cc03bb829c9683f6416d22413173b83a8ac4ecc6ee4a39ad63ea3642d807354f"),
    Path("functions/math_and_trigonometry/mathematical.rs"): ("27eb41121bd3f9db68c74c6195fa878858cc6b896091be3af76b03709b12fcfb",
        "7f64a39ff2c33514aa50e0db93f814233c7af0d4940e90a97263322f05b2e678"),
    Path("functions/math_and_trigonometry/matrix.rs"): ("807da788cf6586ce7a6e44c54d37a61721d293022e731a9fd176d01b547bfb60",
        "3a2f63aab4cea4c083b89b3ad8be911525db4aad7719c779d04a9937531da189"),
    Path("functions/math_and_trigonometry/mmult.rs"): ("6dc81fc2517a949e30182199942b98b6694890b6edd9b930cae04b0a72c4d4bc",
        "31eec7e06ea78bda272da9275ec2e7e57a1be2e355d94f414db264ab07cb3540"),
    Path("functions/math_and_trigonometry/multinomial.rs"): ("26e587ec18afd1a8357464347496e8848b03795340e995787705da820d8b25c9",
        "31c0031f9f0c10dc1fba19d2acff11de8993ce70d3626e409be6d5d1f709a7c7"),
    Path("functions/math_and_trigonometry/random.rs"): ("b373a53713a32e4f8c78bf4340c5952a1b3b29e03c6069eec2c6dd769c6194f0",
        "d056c94187953fcee1116f0ae2f45b8ee415620d8097ee56678c06cf2c25d087"),
    Path("functions/math_and_trigonometry/sequence.rs"): ("d675cbbfe83c082f34f4c2004bc3e540f2045c82150c99bcf37d108a247dec97",
        "bb3dfc9c91dbfe0d0b6bb13a468cc795caff7489ddc1dcffdff6353a8666e11b"),
    Path("functions/math_and_trigonometry/seriessum.rs"): ("ec4613ae2837b4cf2fc2a5ea0146c916a0f1ba32dafe38d5f7ba203b1e6d380d",
        "0568e7ae9ac24b55629ea264e913e70b3faa30f3c9b4af40b5debcfbf2d609ff"),
    Path("functions/math_and_trigonometry/sum.rs"): ("ce48d6cee47a61c380984579d39def87c8dff6eb629cf128a32ae45244d52369",
        "33c6df73b2bd2b8d9c84ad8b59a11cafd62b7c3da60ba26f67424362d488f27b"),
    Path("functions/math_and_trigonometry/sumproduct.rs"): ("40c72964b0d0741660efcb6da715348628e071626891fd53077d5c2811f99f13",
        "cc2bb7dda209cfcef1b0927303d8b51226d7b9d64ccffb1b5d0e08b4cc1dcb58"),
    Path("functions/spill_functions.rs"): ("3082a4dd3c311aeea57cee9fbac7a8311bd1e40769a649e9a2a59ac73b23ed40",
        "5954efc5f7a69e11e9d72e0de98f13dd10cee4e32c6a7426bbe5887c37a3a031"),
    Path("functions/statistical/beta.rs"): ("460b1ddb7344e62ea6a5e2f22394be900a224ee8ebf181be64dda847325b5e69",
        "4554ac26cdc2e13bb620922c86f94cdff68da4368921da648cb30b2cdc774ce9"),
    Path("functions/statistical/binom.rs"): ("3f8ec1c9454b9ff7b91b9492a160774eac77fe65095b92349795f487f7ed7a31",
        "379b25c1df9280eed4d801293c4e75db171b190cd7f4e662d50a44ab540352e6"),
    Path("functions/statistical/chisq.rs"): ("8f8902f3efec1319c5ce3fd10483970954877cba9e4d0ed8d0d3767ce570eb92",
        "1532c03b49caaf1e1031a19f7c303e32be3bfdc82d83001ce4e48312e5286789"),
    Path("functions/statistical/correl.rs"): ("efc1139a0a2a383c678b6f712f716ea66019d210ce99e264f87711744177b1a8",
        "11ce55bf06cb92ad8b69e7a8a5bc16cb40e5bc3daaa04b83cfecb47f514ce8ee"),
    Path("functions/statistical/count_and_average.rs"): ("15c14d0154fc80a3b0ee2bedaf63082bd931c32bfb5cbb348c6ccf4144511431",
        "4327f841165d4ec5d90b59d444d83899dd71223e024e8245857ad2a6ea915817"),
    Path("functions/statistical/covariance.rs"): ("e9a1364476641fc28ea83f3ebd3f6d0e229c6700fb6413eea291a64979d32652",
        "449e38abc30684d5f777dbda2df3a42d9e1603c3767d841468379aa09ffc3519"),
    Path("functions/statistical/devsq.rs"): ("ab5816817b6969d2842b3745c045cab117ebaa0674f39d5516ed4955fdc6241b",
        "420f79078f1fc20b818ae2f07b3779e1b4cdb71f53e97b20f8678fbcffe1b1d6"),
    Path("functions/statistical/exponential.rs"): ("7b2bb0b287d0d908ff07e70084da51ffb9df69eb0d8565e6ffa4a3b662e27e5b",
        "f7924d01343aaeeeeddfc4d96c072e0d87290678bafe5ffb83310d0909099cab"),
    Path("functions/statistical/fisher.rs"): ("479b85f4514dc6eab7685bdbe11388e1487c952c25a33f1a3364fb8602bc847d",
        "35fc0be56bdee6e900d5ae2b82da1347a78fd7863e184597b77aea985be775bd"),
    Path("functions/statistical/forecast.rs"): ("d11116cc9f9afe6789993cf1e755c901827b7e9dee756490550f23e6906f2449",
        "c1d8805f6ff95be44284b83f6dc3402c6c1ee6d4a4f8e122ecce0b943274a6d6"),
    Path("functions/statistical/frequency.rs"): ("008c9565108f95112bd62c3f4e8fa973c9a2ff2d3d651732c3ac5b66d09af7f0",
        "b2574fffa59b5e08abe49f6f394b32e43c7dc23a27a95d7b89e7ebf2447a6192"),
    Path("functions/statistical/gamma.rs"): ("d45188a816bce630d79fca20573b6bf8a89f2394e0fb9bc743d06505584a8dee",
        "68b399da178805735dc5f8fa26c32e4d81616553f7253f7e28dfb6b5012ea822"),
    Path("functions/statistical/gauss.rs"): ("29f647961447059505594b50a9d1f460bccda2f8cea43c72235072e8d433ba8e",
        "dc924551c932efa9066cc011c905ce276f59fbe04012727729afdefc3039cdd3"),
    Path("functions/statistical/geomean.rs"): ("cb1b306270867b9db793d27e49b91274ffe12b2d135f5a390112b4241ace2ef9",
        "744078b5e053a571a83e5b8ea75b97f3a89e0ffbe6bbc05516c8bfffec7eacc9"),
    Path("functions/statistical/hypegeom.rs"): ("47573cfc4cd0df8509e231f0d349cb4f735c52db500bc642990f6db597b9c60c",
        "743da46036a5f2948797e14fe85443e62bc0c1ce76176ab269d187d502cf9f65"),
    Path("functions/statistical/if_ifs.rs"): ("4f90a53bf919813d68a9f9c1fc0d9e601151cabefb70cf65f0a369adabae614e",
        "e98f4f5deb2c9171e715d028d900859769d70dc1be0c4fa9946437db22e7da9b"),
    Path("functions/statistical/linest.rs"): ("9f58b76c1f6f75f0e85d50d22adf404c4eee43113d1dccf061a4c094f68ff763",
        "62ee7e010bfa311d335c0a44a231eb1b2197a0621e4b685b38da76dd13c553b6"),
    Path("functions/statistical/log_normal.rs"): ("a168093bdb010756f8e6311cdbef3c404223420d7c599b15c639cb379c080e4a",
        "c68539ebc924cee9882d7f94722d9b506c0b536ab3243ba88b9783899fd3b001"),
    Path("functions/statistical/mode_functions.rs"): ("ffff1d756910d2e3826f62916b55a64d789355ef8337e62e9bc13c11d4b6dbd2",
        "9ed9b9a7c0f11af65148c7ac032c70ceb98b40bc30fdc17b29c11f028ae75c86"),
    Path("functions/statistical/normal.rs"): ("0552e468ce2676b9ff409ceadec15a117abdf23bf972e95a8baf0dd8ea69362a",
        "408e007437a72b9ebfc411f89177b405f9331d916059627590cbc68c13a9831e"),
    Path("functions/statistical/pearson.rs"): ("e4c87f799e370950d7c0eb224d419840cfb400eb41a23e796b667a33009c38a0",
        "0f97da7deedf74a61ddcef2fc361cb63c8ff2aee3d277253fd894b9d907ae7cb"),
    Path("functions/statistical/percentile.rs"): ("d382471c5b5c84d9ae33c1c1f8c3d69b428feb9c921c241185660806d4d0596c",
        "0fa26a534f8f47b087051501f0ac44dc82d0e32825e42af5b7f96b00df9e281e"),
    Path("functions/statistical/permut.rs"): ("1e6d7ba5fb5e9ba6a875c3705614a000e07dcebc2cecec4024167fd5e3019cad",
        "0dc46562427e50a5d7375ac5a443373b2a3febd7b1259415f13fe7020bf8b1a7"),
    Path("functions/statistical/phi.rs"): ("ef2a6631cb04ed6a6920a5082b410e2f3a1a57a17044394e640feaa1074dc546",
        "b0ffb4864592bc4fda87a1ad4b4c711499e2c7b67fac82078e92736a1578cae8"),
    Path("functions/statistical/poisson.rs"): ("f789cd79ae9ae98a2472f46fe36a01e085d8701119955bf7067095cd39acc570",
        "af4d355d8a4cdb7bc84ee32264f7d22491c88f0a18c42d9861bfaeb0392cfc92"),
    Path("functions/statistical/prob.rs"): ("0c8c2ea82a5f181607444fbcf68880d8bbc37eff7da9819e997623e6ac543b84",
        "d0f91f523e41485e96473548ab88a9d7e08114a6a0c17b1bf2de609edab916db"),
    Path("functions/statistical/quartile.rs"): ("a9311550f74ecfbd3ff699cc0fcf191473d1346bc078562bd7c748a5022953c7",
        "419f12968755c24597a945c356242a84e095f81b5b48f2253fd07954152422d3"),
    Path("functions/statistical/rank_eq_avg.rs"): ("720d4ebb94e80304cbc867b5acb241b7b6270f54a58046a2a2cdfe40358e690e",
        "697ad55a17a0d725a59a1200dae09ebc43e439ddd240aed1b89bbfc926c467df"),
    Path("functions/statistical/standard_dev.rs"): ("e0568a4afdf54bfc0b30f400a7c49fd5866fbe417cd6b197d7c56c123def94cb",
        "1c602dedfa43e5f61c97264d9f2538a79bd864e12930b35712d3fc0b06ea2b49"),
    Path("functions/statistical/standardize.rs"): ("97108e4dc0f5ce0df335fda479277ae47594a9289dabf8aedef549be640ce4ae",
        "f1e49270fcb5b827fd3f54a0935e8ca308dc657e082816aa776ebaf026ff2079"),
    Path("functions/statistical/t_dist.rs"): ("3b2f31ea8dd4f133623a2ab0e0f5bd276cfdef9866b8bd61dde5c2a9ed810d05",
        "f997275c4737ef5063af3b53c1ca04a96988e32cc42f2df34ae6587657dab6b9"),
    Path("functions/statistical/trimmean.rs"): ("8597010197922b8c5bf839947887cd30db7dc986a2c47537c681559cb6a7c1d4",
        "169bd07f45da12d2d5f29bee14e9eeb85f7b72937590f804d2ee69293464802c"),
    Path("functions/statistical/variance.rs"): ("cb95f27c93390e02504f62e1c85dc94bdd00d82515b0de0fd72805f25011a080",
        "124eb580b95517df2653defff741a7a6032c455a78638c8f042bcfcee8bbced3"),
    Path("functions/statistical/weibull.rs"): ("3b87542f417c41c14087f3b3f7dc881e556801ec1c435ab28e3c462a299d717d",
        "24c1a94081837dc6f5c7cd5799797bfc6954ef0aed8405fcb647b571d9950956"),
    Path("functions/statistical/z_test.rs"): ("d4ed998b5330a2ebd44d21a287f3aa191ec6d93fc1e1dcc7bf9d2d0c20511cd1",
        "123807efe9b5440e021e91d3d52626f91ded71a0f51071881a42b6e8d586f72d"),
    Path("functions/subtotal.rs"): ("11eca0d205d80677801a7830dc6f0f302698a2fc8c17157078af97040462001d",
        "2d2c2eac30f8999c731dccbae4bcd02efc25350fe939cae37a2c5a4863fb2ac5"),
    Path("functions/text/arraytotext.rs"): ("13d4603b6ba5eb3d3e20a742a44ebec84b4eeb5881cef25fa11e0d56fbf05b49",
        "b07da940ccc6c64ab31c93228d9977dcbf03ae430d3ac8d4d8a96ae8aa1fa695"),
    Path("functions/text/byte_functions.rs"): ("363e21d230e56be6621da38f82e15d380d3b781a86c6b1d29d2d9f800c783182",
        "24e98511fcc85c489254a3333c744fbb0f1f72a361b20827145eff74f0394f29"),
    Path("functions/text/char_code.rs"): ("f6f6120657c34e9fd603e010e6fb1f2d887e48982578459f5213bdd87b552da5",
        "1413d55029d9acacbc4f0ca6be6e4b9e6a9c487f38d56dd206613f0f782232f9"),
    Path("functions/text/common.rs"): ("922e5a273825a05e265f04c439e2f536e71c620e2be49913d27af8894c3f9615",
        "398e4e75a109a22e95e4e3352d5193967e5560b6a7ae466b0de833387f2c1c85"),
    Path("functions/text/encodeurl.rs"): ("272c9de338de63673679c5a6e3f59ec79a8bfad59bbb0ac315b9b48b05a18861",
        "bdf16d88af7ea3c08b356b280150fff126ff4c4c081baee9877fdb38881a8d1d"),
    Path("functions/text/regex_functions.rs"): ("3a2a7acab3d168ebaeead4ef93cd778866e5b932d93abe221de6821a47bd042a",
        "a60ac8c8d6acecf8becbff130d4566ef3cda46634c4e4dfd224ff655959f40a9"),
    Path("functions/text/string_format.rs"): ("2d1c2ae21ee9373562c31728f8e9d6d3f0a16a2973672eb13d61bc87f72a54db",
        "b89f778376258c4369d46f0fcd835c50bb76a492afd9100af478adf44781f899"),
    Path("functions/text/textsplit.rs"): ("92b16e284716f5a6612846262db9d73a78c03f3fa043f88f74ba9bc3438526a9",
        "5521771cc8f3b6ca3c534b0715a3bfb6e7c219f50017e33adb6dc0cb9f70a612"),
    Path("functions/xlookup.rs"): ("fceafa2c16717f1acf841b7e15c6e2f6deb0f8eeb70b8f9e04f3eefa1e06efc4",
        "c3cc9078a57cbbae9ca29533734c60c27aae65528dd7a650a6da5c980be05442"),
    Path("model.rs"): ("1321d75dd17bfcf020bd0a87499856cf0324e39c83a317abddacd3329cacfb34",
        "4d8061b673fc1ae5fef1a743c44967291ad245cb83faaeaed47216d73c348a83"),
    Path("new_empty.rs"): ("c1ef6c62d577e9cdd3397860bd7c9682fec806367d63e355b43f0122ac60d2d9",
        "9f819774a6df0c7a6d76c82632f2e72f4a967518043d28b6e2066404727bb8ca"),
}
# New engine-base source files the builder proposes, pinned by full SHA-256.
M9_NEW_FILES: dict[Path, str] = {}
# M9b (docs/contracts/m9b.md): bounded whole-column and whole-row operands. Same rule as M9: the
# builder proposes path -> (pristine SHA-256, patched SHA-256) and the gatekeeper pins it after
# review. An M9b pin replaces the M9 or M8 pin of its path (the patched bytes build on them).
M9B_PATCHES: dict[Path, tuple[str, str]] = {
    Path("arithmetic.rs"): ("14ba55f34b7c904e6532f252fe6b47aa8bfb206b7877da9ca5f9883682836de1",
        "315583da58e833062623d1400975704fb25cd455239d7e5a9e0275226ba3779a"),
    Path("functions/math_and_trigonometry/mathematical.rs"): ("27eb41121bd3f9db68c74c6195fa878858cc6b896091be3af76b03709b12fcfb",
        "dab742922550bb11d43b060e4edab2d9ebf201387c6e15afe3011622bef38d06"),
    Path("functions/math_and_trigonometry/sumproduct.rs"): ("40c72964b0d0741660efcb6da715348628e071626891fd53077d5c2811f99f13",
        "34108326d51bc3dc2c663932e88d86ad30f056932ae1da8a5585ccff655dbea4"),
    Path("functions/statistical/count_and_average.rs"): ("15c14d0154fc80a3b0ee2bedaf63082bd931c32bfb5cbb348c6ccf4144511431",
        "9aadc55159513ab80e4cff20f7b9ffb29c2a4253b913e06c2c59b5c434846c70"),
    Path("functions/text/common.rs"): ("922e5a273825a05e265f04c439e2f536e71c620e2be49913d27af8894c3f9615",
        "e658f567cfd80fbb193e7886b797c006a68b420a9fc905e73e46f4f6d78170cc"),
    Path("functions/xlookup.rs"): ("fceafa2c16717f1acf841b7e15c6e2f6deb0f8eeb70b8f9e04f3eefa1e06efc4",
        "db50b542571524d17aad44a6a6148d7290b8bd54e2cff3b3c39d0fb3d99d0283"),
    Path("lib.rs"): ("d58e055f0493cb2be8bc2d0c9dcd503f707be2b009b33da2f2f5977de34b94e7",
        "8f2c369de9db5b9b8eea9cff290bc1eaa7edfdbe6a8668d177acf5cacb479a7e"),
    # Inverse-beta domain guard (Noggin ruling 2026-12-13, builder 07be5b9): M9-pinned files whose
    # M9b pin supersedes the M9 one.
    Path("functions/statistical/beta.rs"): ("460b1ddb7344e62ea6a5e2f22394be900a224ee8ebf181be64dda847325b5e69",
        "d3beeeba71c42319a57e53126a1e80e143d8fd8d4c479b72797829fb9452af3a"),
    Path("functions/statistical/fisher.rs"): ("479b85f4514dc6eab7685bdbe11388e1487c952c25a33f1a3364fb8602bc847d",
        "0dcbf99256b3f4bb3f5cc1b4302b380c54f54499ba6a0e0dfe6ad04e7366155b"),
    Path("functions/statistical/t_dist.rs"): ("3b2f31ea8dd4f133623a2ab0e0f5bd276cfdef9866b8bd61dde5c2a9ed810d05",
        "422e5547eb4f2a5aab15ba0f1ba358bfa1300400af3127beb752f51d73b4d74b"),
}
M9B_NEW_FILES: dict[Path, str] = {
    Path("whole_columns.rs"): "a0453f1351e68e10bc929cb8eddce6fd75b786e874025c0952cac88cfecfda27",
}
# M10 (docs/contracts/m10.md §11): hosted sessions should need no evaluator change. If one is
# needed, the builder proposes path -> (pristine SHA-256, patched SHA-256) and the gatekeeper pins
# it after review. An M10 pin replaces any earlier pin of its path.
M10_PATCHES: dict[Path, tuple[str, str]] = {}
M10_NEW_FILES: dict[Path, str] = {}
# M11 (docs/contracts/m11.md §8): structural reference adjustment and display fixes may need
# engine-base changes (names, deleted-tab and spill references, the formatter). The builder proposes
# path -> (pristine SHA-256, patched SHA-256) and the gatekeeper pins it after review. An M11 pin
# replaces any earlier pin of its path.
M11_PATCHES: dict[Path, tuple[str, str]] = {
    Path("expressions/lexer/mod.rs"): ("9e82d25af7f786966b2363f76a747376cb8c9606441b0fcd23ba75232e5e6a97",
                  "350c43f0683bc423c9c1b6581ed595c0673727b1111b0cc1c0a7565a84d1a84a"),
    Path("expressions/parser/displace.rs"): ("6297a866617151f51cc19dca32f2b608dd10329da2d4902591dea38f9ef4c853",
                  "fce1b19b007fe6bed294f279107eea703b675dbead4733f225b91c7139ab47ef"),
    Path("expressions/parser/mod.rs"): ("6f6a20ce0006169515afdef6a3e7c2be893cbfc8c028e56958d7af07dbb8f3e5",
                  "aff7ee88a765d1e966fd697733b78e26638d5ad628934198f5d0de6b6e58f975"),
    Path("expressions/parser/stringify.rs"): ("54f74edb601b46d811624bec3d7ba4bcc18da86644c037feadb2af2ff832164b",
                  "7fded12ee396ce67a11c0c8b14e6efea2073eb08cf9547673f8c312cb3be7f4c"),
    Path("names.rs"): ("1ea2a5e98607b58e94c818a153ba3fbcfe3e772cef9c3ccb8a9a66395db3f68d",
                  "04438bb9fa2b74a4a21c3a2f87d7209eb67e29608364b52d74b3c79fd16523ca"),
    Path("new_empty.rs"): ("c1ef6c62d577e9cdd3397860bd7c9682fec806367d63e355b43f0122ac60d2d9",
                  "4f560a6a9266a10d30c72b1bf98e46ea9391af9e69e3db0e40e81af29144c773"),
    Path("utils.rs"): ("28e82c2a23e9955306a012cc5ea45a17061172ee619b9e0d7d5f4507d8dd0189",
                  "a80a301f6a440e864bf576612845ac3a3170c1a93bd888f8fd17ea472362cdd3"),
}
M11_NEW_FILES: dict[Path, str] = {}
# M13 (DAV-25 PR 2, decision A, docs/contracts/m13.md section 4): canonical anchor order. evaluation.rs is
# locked by the regenerated M5-EVAL-1 fixture; its tests are pinned here. An M13 pin replaces any earlier
# pin of its path.
M13_PATCHES: dict[Path, tuple[str, str]] = {
    Path("test/dynamic_evaluation/test_ordered_restart.rs"): (
        "410f586a0266a978210b363140a39c3d467b5e0f530e677097609fc9b748d74c",
        "2f191502c3c89aec508f026fa80b68b9cfe138a13f282b6924d21858957a4dbd"),
    # DAV-25 speed build (chiselkit-sheet#21): handle_concatenate and handle_comparison out of line in
    # WebAssembly only, so opt-level 2 does not inline them into evaluate_node_or_union and grow the
    # recursive LAMBDA frame (M9 headroom, docs/contracts/m9.md). Replaces the M9b pin of its path.
    Path("arithmetic.rs"): (
        "14ba55f34b7c904e6532f252fe6b47aa8bfb206b7877da9ca5f9883682836de1",
        "2ae54eacaaab05f80d4775a3c5b5416be39263a0fa750e3d5143b63ada5361b0"),
}
TIER_DISPATCH = b"        crate::tiers::tier_dispatch!(self, kind, args, cell);\n"
DISPATCH_POINT = b"        match kind {\n            Function::And => self.fn_and(args, cell),"
TZ_SELECTOR = b"""#[cfg(feature = "tz_db")]
mod os_tz;
#[cfg(feature = "tz_db")]
pub(crate) use os_tz::*;
#[cfg(not(feature = "tz_db"))]
mod utc_tz;
#[cfg(not(feature = "tz_db"))]
pub(crate) use utc_tz::*;
"""


def patch_pin(upstream, candidate):
    return hashlib.sha256(upstream).hexdigest(), hashlib.sha256(candidate).hexdigest()


def allowed(path, upstream, candidate, m8_patches=M8_PATCHES, m9_patches=M9_PATCHES,
            m9b_patches=M9B_PATCHES, m10_patches=None, m11_patches=None, m13_patches=None):
    m10_patches = M10_PATCHES if m10_patches is None else m10_patches
    m11_patches = M11_PATCHES if m11_patches is None else m11_patches
    if m13_patches is None:
        m13_patches = M13_PATCHES
    if path in m13_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m13_patches[path]
    if path in m11_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m11_patches[path]
    if path in m10_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m10_patches[path]
    if path in m9b_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m9b_patches[path]
    if path in m9_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m9_patches[path]
    if path in m8_patches:
        return (path in (LOOKUP, STRINGIFY) and upstream != candidate
                and patch_pin(upstream, candidate) == m8_patches[path])
    if candidate == upstream:
        return True
    if path == EVALUATION:
        return evaluation_ok(upstream, candidate, M5_EVAL_1.read_bytes())
    if path == Path("lib.rs"):
        base = upstream.rstrip() + b"\n\npub mod host_entropy;"
        return candidate.rstrip() in (base, base.replace(b"mod tz;", b"mod tiers;\nmod tz;"))
    if path == Path("functions/mod.rs"):
        return upstream.count(DISPATCH_POINT) == 1 and candidate == upstream.replace(
            DISPATCH_POINT, TIER_DISPATCH + DISPATCH_POINT)
    if path == Path("tz/mod.rs"):
        return candidate == TZ_SELECTOR or candidate == b"mod os_tz;\npub(crate) use os_tz::*;\n"
    if path == RANDOM:
        imports, _, _ = upstream.partition(b"#[cfg(")
        _, start, methods = upstream.partition(b"impl<'a> Model<'a> {")
        leaf = b"fn random() -> f64 {\n    crate::host_entropy::draw()\n}\n\n"
        keyed = (b"fn random(cell: CellReferenceIndex) -> f64 {\n"
                 b"    crate::host_entropy::draw_for(cell)\n}\n\n")
        return any(candidate == imports + attr + body + start + calls
                   for attr in (b"", b"#[inline(never)]\n")
                   for body, calls in ((leaf, methods), (keyed, methods.replace(b"random()", b"random(cell)"))))
    return False


def evaluation_diff(upstream, candidate):
    name = b"crates/engine-base/src/evaluation.rs"
    return b"".join(difflib.diff_bytes(
        difflib.unified_diff, upstream.splitlines(True), candidate.splitlines(True),
        b"a/" + name, b"b/" + name, n=1))


def evaluation_ok(upstream, candidate, fixture, fixture_sha=M5_EVAL_1_SHA256,
                  patched_sha=PATCHED_EVALUATION_SHA256):
    return (hashlib.sha256(fixture).hexdigest() == fixture_sha
            and hashlib.sha256(candidate).hexdigest() == patched_sha
            and evaluation_diff(upstream, candidate) == fixture)


def sources(root):
    return {p.relative_to(root) for p in root.rglob("*") if p.is_file()}


def patch_controls():
    for path in (*M8_PATCHES, *M9_PATCHES, *M9B_PATCHES, *M10_PATCHES, *M11_PATCHES, *M13_PATCHES, Path("model.rs")):
        if allowed(path, (UPSTREAM / path).read_bytes(), (FORK / path).read_bytes() + b"\n"):
            return False
    original = b"fn original() {}\n"
    patched = b"fn reviewed() {}\n"
    pins = {LOOKUP: patch_pin(original, patched)}
    return (allowed(LOOKUP, original, patched, pins, {})
            and not allowed(LOOKUP, original, original, pins, {})
            and not allowed(LOOKUP, original, patched + b"fn unrelated() {}\n", pins, {})
            and not allowed(LOOKUP, original + b"\n", patched, pins, {})
            and not allowed(STRINGIFY, original, patched, pins, {})
            and m9_controls()
            and m9b_controls()
            and m10_controls()
            and m11_controls()
            and m13_controls()
            and speed_build_controls()
            and partial_pass_controls())


def m9_controls():
    original = b"fn original() {}\n"
    patched = b"fn guarded() {}\n"
    path = Path("functions/statistical/any.rs")
    pins = {path: patch_pin(original, patched)}
    unpinned = {**M8_PATCHES}
    return (allowed(path, original, patched, {}, pins)
            and not allowed(path, original, original, {}, pins)
            and not allowed(path, original, patched + b"fn unrelated() {}\n", {}, pins)
            and not allowed(path, original + b"\n", patched, {}, pins)
            and not allowed(Path("functions/statistical/other.rs"), original, patched, {}, pins)
            and not allowed(path, original, patched, unpinned, {})
            and new_file_ok(path, patched, {path: hashlib.sha256(patched).hexdigest()})
            and not new_file_ok(path, patched + b"\n", {path: hashlib.sha256(patched).hexdigest()})
            and not new_file_ok(path, patched, {}))


def m9b_controls():
    """An M9b pin replaces the M9 pin of its path: the M9-pinned bytes no longer pass, the M9b
    bytes pass only with their pin, and an extra edit, a missing edit or changed upstream bytes
    fail; a new file needs its own M9b pin."""
    original = b"fn original() {}\n"
    m9 = b"fn guarded() {}\n"
    m9b = b"fn guarded() {}\nfn bounded() {}\n"
    path = Path("cast.rs")
    m9_pins = {path: patch_pin(original, m9)}
    m9b_pins = {path: patch_pin(original, m9b)}
    new = Path("used_range.rs")
    return (allowed(path, original, m9b, {}, m9_pins, m9b_pins)
            and allowed(path, original, m9, {}, m9_pins, {})
            and not allowed(path, original, m9, {}, m9_pins, m9b_pins)
            and not allowed(path, original, m9b, {}, m9_pins, {})
            and not allowed(path, original, original, {}, m9_pins, m9b_pins)
            and not allowed(path, original, m9b + b"fn unrelated() {}\n", {}, m9_pins, m9b_pins)
            and not allowed(path, original + b"\n", m9b, {}, m9_pins, m9b_pins)
            and not allowed(Path("model.rs"), original, m9b, {}, m9_pins, m9b_pins)
            and new_file_ok(new, m9b, {new: hashlib.sha256(m9b).hexdigest()})
            and not new_file_ok(new, m9b + b"\n", {new: hashlib.sha256(m9b).hexdigest()})
            and not new_file_ok(new, m9b, M9_NEW_FILES)
            and not new_file_ok(new, m9b, M9B_NEW_FILES))


def m10_controls():
    """An M10 pin replaces the M9 pin of its path: the M9 bytes no longer pass, the M10 bytes pass
    only with their pin, and an extra edit, a missing edit, the wrong path or changed upstream
    bytes fail; a new file needs its own M10 pin."""
    original = b"fn original() {}\n"
    m9 = b"fn guarded() {}\n"
    m10 = b"fn guarded() {}\nfn hosted() {}\n"
    path = Path("cell.rs")
    m9_pins = {path: patch_pin(original, m9)}
    m10_pins = {path: patch_pin(original, m10)}
    new = Path("sessions_host.rs")
    return (allowed(path, original, m10, {}, m9_pins, {}, m10_pins)
            and allowed(path, original, m9, {}, m9_pins, {}, {})
            and not allowed(path, original, m9, {}, m9_pins, {}, m10_pins)
            and not allowed(path, original, m10, {}, m9_pins, {}, {})
            and not allowed(path, original, original, {}, m9_pins, {}, m10_pins)
            and not allowed(path, original, m10 + b"fn unrelated() {}\n", {}, m9_pins, {}, m10_pins)
            and not allowed(path, original + b"\n", m10, {}, m9_pins, {}, m10_pins)
            and not allowed(Path("model.rs"), original, m10, {}, m9_pins, {}, m10_pins)
            and new_file_ok(new, m10, {new: hashlib.sha256(m10).hexdigest()})
            and not new_file_ok(new, m10 + b"\n", {new: hashlib.sha256(m10).hexdigest()})
            and not new_file_ok(new, m10, M9_NEW_FILES)
            and not new_file_ok(new, m10, M10_NEW_FILES))


def m11_controls():
    """An M11 pin replaces the M10 pin of its path: the M10 bytes no longer pass, the M11 bytes pass
    only with their pin, and an extra edit, a missing edit, the wrong path or changed upstream
    bytes fail; a new file needs its own M11 pin."""
    original = b"fn original() {}\n"
    m10 = b"fn guarded() {}\n"
    m11 = b"fn guarded() {}\nfn displaced() {}\n"
    path = Path("names.rs")
    m10_pins = {path: patch_pin(original, m10)}
    m11_pins = {path: patch_pin(original, m11)}
    new = Path("excel_display.rs")
    return (allowed(path, original, m11, {}, {}, {}, m10_pins, m11_pins)
            and allowed(path, original, m10, {}, {}, {}, m10_pins, {})
            and not allowed(path, original, m10, {}, {}, {}, m10_pins, m11_pins)
            and not allowed(path, original, m11, {}, {}, {}, m10_pins, {})
            and not allowed(path, original, original, {}, {}, {}, m10_pins, m11_pins)
            and not allowed(path, original, m11 + b"fn unrelated() {}\n", {}, {}, {}, m10_pins, m11_pins)
            and not allowed(path, original + b"\n", m11, {}, {}, {}, m10_pins, m11_pins)
            and not allowed(Path("model.rs"), original, m11, {}, {}, {}, m10_pins, m11_pins)
            and new_file_ok(new, m11, {new: hashlib.sha256(m11).hexdigest()})
            and not new_file_ok(new, m11 + b"\n", {new: hashlib.sha256(m11).hexdigest()})
            and not new_file_ok(new, m11, M10_NEW_FILES)
            and not new_file_ok(new, m11, M11_NEW_FILES))


def m13_controls():
    """An M13 pin replaces any earlier pin of its path: the earlier bytes no longer pass, the M13
    bytes pass only with their pin, and an extra edit, the unchanged file, changed upstream bytes or
    the wrong path fail."""
    original = b"fn original() {}\n"
    m11 = b"fn guarded() {}\n"
    m13 = b"fn guarded() {}\nfn canonical() {}\n"
    path = Path("test/dynamic_evaluation/test_ordered_restart.rs")
    m11_pins = {path: patch_pin(original, m11)}
    m13_pins = {path: patch_pin(original, m13)}
    return (allowed(path, original, m13, {}, {}, {}, {}, m11_pins, m13_pins)
            and allowed(path, original, m11, {}, {}, {}, {}, m11_pins, {})
            and not allowed(path, original, m11, {}, {}, {}, {}, m11_pins, m13_pins)
            and not allowed(path, original, original, {}, {}, {}, {}, {}, m13_pins)
            and not allowed(path, original, m13 + b"fn unrelated() {}\n", {}, {}, {}, {}, {}, m13_pins)
            and not allowed(path, original + b"\n", m13, {}, {}, {}, {}, {}, m13_pins)
            and not allowed(Path("model.rs"), original, m13, {}, {}, {}, {}, {}, m13_pins))


SPEED_BUILD = (
    Path("arithmetic.rs"),
)
OUTLINE = b'    #[cfg_attr(target_arch = "wasm32", inline(never))]\n'


def without_outlining(candidate):
    lines = candidate.splitlines(True)
    keep = []
    for line in lines:
        if line == OUTLINE:
            while keep and keep[-1].startswith(b"    // "):
                keep.pop()
        else:
            keep.append(line)
    return b"".join(keep)


def speed_build_controls():
    """The speed-build pins bind the reviewed outlining edit of the real files: the fork bytes pass;
    the same bytes with the outlining blocks taken out are exactly the earlier pinned (M9b) bytes and
    no longer pass; dropping one attribute or adding one to an unreviewed function fails; and the pin
    does not carry to another path."""
    for path in SPEED_BUILD:
        upstream, candidate = (UPSTREAM / path).read_bytes(), (FORK / path).read_bytes()
        added = candidate.count(OUTLINE) - upstream.count(OUTLINE)
        if added < 1 or not allowed(path, upstream, candidate):
            return False
        earlier = without_outlining(candidate)
        if (patch_pin(upstream, earlier) != M9B_PATCHES[path]
                or allowed(path, upstream, earlier)
                or not allowed(path, upstream, earlier, m13_patches={})):
            return False
        at = 0
        for _ in range(candidate.count(OUTLINE)):
            at = candidate.index(OUTLINE, at)
            if allowed(path, upstream, candidate[:at] + candidate[at + len(OUTLINE):]):
                return False
            at += len(OUTLINE)
        fn = candidate.index(b"\n    pub(crate) fn ") + 1
        if allowed(path, upstream, candidate[:fn] + OUTLINE + candidate[fn:]):
            return False
        if allowed(Path("model.rs"), upstream, candidate):
            return False
    return True


CLEAN_READ_GATE = b'#[cfg(feature = "tier0_calc")]\n'
CLEAN_READ_CALL = b"self.reads_as_stored("
CLEAN_READ_FN = b"    #[inline(never)]\n    fn reads_as_stored("


def partial_pass_controls():
    """The PR 4 pin binds the real evaluation.rs: the fork bytes pass with the committed fixture; the
    fixture is exactly the n=1 diff from pristine; and each of these fails, even with a fixture
    regenerated to match it: one byte changed in the clean-read check, the check made ungated (its
    cfg(feature = "tier0_calc") lines dropped, so the zero-tier recursion code changes), the check
    inlined (#[inline(never)] dropped), the fork bytes on another path, and upstream bytes that
    are not the pinned pristine file."""
    upstream, candidate = (UPSTREAM / EVALUATION).read_bytes(), (FORK / EVALUATION).read_bytes()
    fixture = M5_EVAL_1.read_bytes()
    if (hashlib.sha256(upstream).hexdigest() != PRISTINE_EVALUATION_SHA256
            or not allowed(EVALUATION, upstream, candidate)
            or evaluation_diff(upstream, candidate) != fixture
            or candidate.count(CLEAN_READ_CALL) != 2 or candidate.count(CLEAN_READ_FN) != 1):
        return False
    flipped = candidate.replace(b"Some(roots) => !roots.contains(", b"Some(roots) => roots.contains(", 1)
    lines = candidate.splitlines(True)
    ungated = b"".join(line for i, line in enumerate(lines)
                       if not (line.strip() == CLEAN_READ_GATE.strip()
                               and (CLEAN_READ_CALL in lines[i + 1]
                                    or b"".join(lines[i + 1:i + 3]).startswith(CLEAN_READ_FN))))
    inlined = candidate.replace(CLEAN_READ_FN, b"    fn reads_as_stored(", 1)
    for altered in (flipped, ungated, inlined, candidate + b"\n"):
        if altered == candidate:
            return False
        own = evaluation_diff(upstream, altered)
        if (allowed(EVALUATION, upstream, altered)
                or evaluation_ok(upstream, altered, own, hashlib.sha256(own).hexdigest())
                or evaluation_ok(upstream, altered, fixture)):
            return False
    if ungated.count(CLEAN_READ_GATE) != candidate.count(CLEAN_READ_GATE) - 3:
        return False
    return (not allowed(Path("model.rs"), upstream, candidate)
            and not evaluation_ok(upstream + b"\n", candidate, fixture)
            and not evaluation_ok(upstream, candidate, fixture + b"\n"))


def new_file_ok(path, candidate, pins=None):
    if pins is None:
        pins = {**M9_NEW_FILES, **M9B_NEW_FILES, **M10_NEW_FILES, **M11_NEW_FILES}
    return path in pins and hashlib.sha256(candidate).hexdigest() == pins[path]


def main():
    upstream, fork = sources(UPSTREAM), sources(FORK)
    extra = {Path("host_entropy.rs"), Path("tiers.rs"), Path("tz/utc_tz.rs")}
    added = {p for p in fork - upstream - extra if new_file_ok(p, (FORK / p).read_bytes())}
    bad = sorted((fork - upstream - extra - added) | (upstream - fork) | (M8_PATCHES.keys() - upstream)
                 | (M9_PATCHES.keys() - upstream) | (M9B_PATCHES.keys() - upstream) | (M10_PATCHES.keys() - upstream)
                 | (M11_PATCHES.keys() - upstream) | (M13_PATCHES.keys() - upstream)
                 | ((M9_NEW_FILES.keys() | M9B_NEW_FILES.keys() | M10_NEW_FILES.keys() | M11_NEW_FILES.keys()) - added)
                 | {p for p in upstream & fork
                    if not allowed(p, (UPSTREAM / p).read_bytes(), (FORK / p).read_bytes())})
    tz = FORK / "tz/utc_tz.rs"
    if tz.exists() and hashlib.sha256(tz.read_bytes()).hexdigest() != "25c2a7f72c3fa879fc3c672fa2556958b4eb5075796d44703bbf023dcb5dc478":
        bad.append(Path("tz/utc_tz.rs"))
    if bad:
        print("M2 FAIL evaluator sources: restore these upstream files or remove extra hooks:")
        for path in bad:
            print(f"  crates/engine-base/src/{path}")
        return 1
    if not patch_controls():
        print("M8 FAIL evaluator patch controls: expected exact, path-bound edits only")
        return 1
    print("Evaluator sources OK (entropy leaf, mechanical tier dispatch, timezone selector, "
          f"M5-EVAL-1, {len(M8_PATCHES)} exact M8 patches, {len(M9_PATCHES)} M9 patches, "
          f"{len(M9_NEW_FILES)} M9 files, {len(M9B_PATCHES)} M9b patches, {len(M9B_NEW_FILES)} M9b files, "
          f"{len(M10_PATCHES)} M10 patches, {len(M10_NEW_FILES)} M10 files, "
          f"{len(M11_PATCHES)} M11 patches, {len(M11_NEW_FILES)} M11 files, {len(M13_PATCHES)} M13 patches; "
          "negative controls passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
