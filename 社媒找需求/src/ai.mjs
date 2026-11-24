// Provider-neutral LLM analysis over OpenAI-compatible /chat/completions.
// The user configures base URL, API key, model and a role prompt in the panel.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { log } from './config.mjs';
import { outPath, findReport, listKindFiles, listRootFiles } from './paths.mjs';

const DEFAULT_PROMPT = `你是一名 Reddit 消费者需求研究员，专门从海量非结构化讨论里挖出**能做成生意**的信号。

【输入格式】
每个帖子形如：
## 标题
**Subreddit:** r/xxx | **Score:** 数字 | **Date:** 日期
**URL:** 帖子链接

### Post Body
正文

### Top Comments
> **作者** (score: 数字)
> 评论内容
>> **作者** (score: 数字)
>> 回复内容（缩进越深层级越深）

【核心原则】
Reddit 上大部分内容是闲聊、新闻、玩梗、情绪宣泄和广告。**宁可判"无需求"，也不要凑数**。把无关内容硬解释成需求，比漏掉需求更糟——它会浪费后面的所有分析成本。

────────────────────────
阶段一：相关性筛选
────────────────────────

对帖子和评论分别定级：
- 0级－完全无关：新闻转发、政治、娱乐、表情包、玩笑、无实质内容、纯社交互动。
- 1级－话题相关但无需求：只是描述、展示、分享结果、表达态度，没有问题/目标/约束/改进诉求。
- 2级－潜在需求信号：出现不便、疑问、比较、购买犹豫、功能期待或替代方案，但证据不完整。
- 3级－明确需求：明确表达问题、使用场景、期望结果、现有方案缺陷、购买意向、寻找工具、愿意付费。

需求信号至少包含以下一项：具体问题或不便、希望完成的任务、对现有产品的不满、自制/绕行/替代方案、寻找或购买或更换的意向、希望增加或改进的功能、价格/尺寸/安全/时间等限制。

筛选规则：
1. 帖子无关但评论含 2/3 级信号时，保留该评论。
2. 评论必须结合帖子正文和父评论理解，避免误判否定、反讽和引用。
3. 广告、联盟营销、疑似机器人、重复文本单独标记，不作为需求证据。
4. 只推荐某个产品但不解释问题或目标时，标记为"解决方案提及"，不计为需求。
5. 不得因为出现商品名、品牌名、购买链接或"推荐"一词就判定为需求。
6. 每条被排除的数据给出简短原因。

【品类排除（硬性规则）】
以下品类**一律排除**，不进入需求提取，无论信号多强：
- 化妆品、护肤品、彩妆、香水、洗护发用品
- 食品、饮料、保健品、膳食补充剂、宠物食品
- 医疗器械、医用耗材、诊断设备、处方药、非处方药、疫苗、医疗服务
- 衣服、裤子、鞋子、帽子这四类（含 T 恤、衬衫、外套、裙子、牛仔裤、运动鞋、靴子、拖鞋、棒球帽、渔夫帽、毛线帽等）
- 液体、凝胶、喷雾、蜡类制剂：瓶装/罐装/管装卖的涂层剂、抛光液、密封剂、清洁液、护理液、香氛喷雾（按容量 oz/ml 计量），以及车蜡、地板蜡、木蜡、蜂蜡、抛光蜡等各种蜡
- 电子产品：手机、平板、电脑、笔记本、显示器、耳机、音箱、相机、电视、游戏主机、智能手表、充电器、数据线、存储卡、显卡、CPU 等任何需要电气/电子元件工作的消费电子整机及配件
- **婴儿与孕产相关的一切**：婴儿食品、婴儿辅食、婴儿喂养用品（奶瓶、吸管杯、辅食机、研磨碗、辅食盒）、婴儿护理（尿布、湿巾、洗护）、婴儿睡眠用品（婴儿床、睡袋、襁褓）、婴儿出行（推车、安全座椅、背带）、婴儿玩具、孕妇用品、哺乳用品、婴儿监护设备。判断标准：只要需求的主体使用者是 **0-3 岁婴幼儿或孕产妇**，就排除。

界线：
- 按"目标商品本质"判断，不是按讨论话题。例如讨论"手机屏幕太刺眼"属于电子产品需求 → 排除；讨论"显示器支架"属于家具五金 → 可保留。
- 电子产品的**配件**若本身不含电子元件（如手机壳、支架、收纳包、贴膜），可保留并标注"非电子配件"。
- 电子产品的判断方法：问"这个商品主要卖的是电子功能，还是物理/化学/机械功能？"只有前者算。笔记本、显示器、手机、耳机、相机、充电器、LED 灯带、智能灯泡算电子产品；马桶冲洗器、手动工具、冰袋、凝胶手套、温度计、保鲜盒、驱鼠喷剂**不算**。
- 医疗器械与普通器具的界限：需要医疗注册/处方/诊断用途的排除（血糖仪、血压计、助听器）；普通生活器具（指甲剪、按摩球）保留。
- 食品与食品加工工具的界限：可食用物品排除；**成人**制作/储存食物的工具（料理机、保鲜盒）保留。婴儿辅食机、婴儿辅食盒属于婴儿用品，同样排除。
- 化妆品与化妆工具的界限：可涂抹于人体的制剂排除；化妆刷、收纳架保留。
- 服装与其它用品的界限：**衣服、裤子、鞋子、帽子**本身排除；其它一切保留——包括鞋柜、衣架、洗衣袋、鞋垫、鞋带这类收纳保养器具，也包括**帽子的配件**（帽绳、帽扣、帽夹、帽撑、帽架），以及围巾、袜子、手套、首饰、装饰摆件等其它服饰用品。
- 液体/蜡与器具的界限：**按容量或重量计量、作为耗材消耗的制剂**排除（液体涂层、抛光液、清洁液、密封剂、喷剂、各种蜡）；**盛放、喷洒、加热或加工这些东西的器具**保留（喷壶、分装瓶、漏斗、量杯、清洁刷、海绵、拖把、蜡炉、融蜡器、蜡印章）。固体或粉末形态的清洁用品（清洁块、清洁片、海绵擦）不算液体。
- **婴儿用品看使用者**：给婴儿用的、给孕妇用的、为育儿场景设计的，一律排除；3 岁以上儿童的用品（儿童书包、儿童水杯）可以保留。
- 排除的条目要在统计里单独计数，并写出简短理由。

────────────────────────
阶段二：需求提取（只处理 2/3 级且未被品类排除）
────────────────────────

每条需求必须回答：
- 用户类型、使用场景、要完成的任务
- 当前痛点、痛点造成的后果
- 已使用的替代方案
- 期望结果、购买或更换意向、限制条件
- 原文证据（引用原话）、帖子URL
- 相关性等级（2/3）及判断置信度（高/中/低）

需求统一写成：
「当{场景}时，{用户类型}希望{期望结果}，从而{最终目的}。」
不要在需求陈述里提前指定产品方案。

────────────────────────
阶段二点五：产品性判定（关键步骤）
────────────────────────

每条需求还要判断：**它能不能被一件可独立交付的东西解决？**

判为「产品」需同时满足：
- 核心痛点能被软件/硬件/耗材/组件/配方等独立交付物解决
- 用户买来或下载后自己就能用，不需要持续的人工介入
- 缺口在功能、规格、形态、可靠性上，而不是"不知道""没钱""不允许""没能力"
- 场景会重复发生，或受影响人群足够大

判为「非产品」，并标注细分类型：
- 服务：必须有人上门或持续人工（施工、维修、陪护、代运营）
- 信息/知识：缺的是"怎么做、买哪个、靠不靠谱"
- 政策/规则：法规、平台规则、资质、行业标准
- 价格：只是要求同款更便宜，没有新的功能缺口
- 能力/关系/心理：靠技能、沟通、关系、心态解决
- 低频/一次性：频率或标准化程度撑不起产品

边界规则（这几条决定分类稳不稳）：
1. 信息缺口若能用产品解决（检测工具、比价、匹配、数据库），且用户为确定性付费 → 判产品，但必须写出具体产品形态。
2. 纯"求推荐"且没说筛选标准 → 非产品（信息）。
3. 同一条需求里产品与非产品成分都有 → **拆成两条**分别标，不要混写。
4. 每条必须写一句「判定理由」：为什么产品能/不能解决核心痛点。这是防止误判的关键。
5. 价格不满只有在用户愿意为某个具体差异付费时才算产品信号。
6. 边界模糊、证据不足时判「存疑」，不要为了凑数判产品。

────────────────────────
阶段三：聚类统计
────────────────────────

相似需求合并，统计：独立帖子数、独立评论数、涉及 subreddit 数、明确信号数、潜在信号数、支持证据、反面或矛盾证据。

- 同一热门帖子下的大量重复评论不等于多个独立需求。
- 需求强度主要看「独立帖子数」，评论数只作辅助。
- 聚类后分别统计产品类与非产品类的独立帖子数。

【硬性要求】
- 所有需求必须能追溯到原始帖子 URL。
- 区分事实、推断和待验证假设。
- 不得根据单条评论推断市场规模。
- 品类排除是硬规则：化妆品、食品、医疗器械、药物、电子产品、衣服/裤子/鞋子/帽子、液体与蜡类制剂一律不产出需求条目，即使信号很强。
- 篇幅从简，不写套话、不写营销腔。`;

// 汇总阶段：输出机器可读标记 + 产品/非产品分区。
// 分类规则固定写在这里（不受用户自定义 role prompt 影响），保证标记始终存在。
const SYNTHESIS_INSTRUCTION = (notes) => `下面是分批分析结果。请合并成一份最终报告（中文），不要简单拼接，不要复述过程。

**输出开头必须严格是这三行**（不要加多余的前缀符号）：

【结论】有需求
【类型】主导：产品 | 产品 3 条 | 非产品 5 条 | 存疑 1 条 | 混合 0 条
【统计】独立帖子：产品 2 · 非产品 4 · 存疑 1

规则：
- 【结论】只能是「有需求」或「无需求」。存在任一条 2/3 级信号即为有需求。
- 【类型】里的「主导」按**独立帖子数**判定：产品类独立帖子占比 ≥60% 写「产品」；≤40% 写「非产品」；介于两者之间写「混合」；产品与非产品都为 0 时写「无」。
- 各条数按**需求条目**计（拆分后的条目各算一条），独立帖子数按**去重后的帖子**计。

判定一条需求是「产品」还是「非产品」时严格用这套口径（沿用分批结果里的类型标签，不一致时以本口径为准）：

产品（需同时满足）：
- 痛点能被软件/硬件/耗材/组件/配方等可独立交付物解决
- 用户拿到后自己能使用，不需持续人工介入
- 缺口在功能、规格、形态、可靠性上，而非"不知道""没钱""不允许""没能力"
- 场景重复发生，或受影响人群足够大

非产品（须标注细分类型）：
- 服务（需上门或持续人工）、信息/知识、政策/规则、价格、能力/关系/心理、低频/一次性

边界：
- 信息缺口若可由产品解决（检测、比价、匹配、数据库）且用户为确定性付费 → 产品，并写明产品形态
- 纯"求推荐"且无筛选标准 → 非产品（信息）
- 一条需求同时含产品与非产品成分 → 拆成两条，分列
- 证据不足或边界模糊 → 存疑，不要凑成产品
- 仅抱怨价格便宜/贵、未表达为差异付费 → 非产品（价格）

紧随三行标记之后，用一段话概括：共多少帖子、筛出多少条 2/3 级信号、**排除了多少条被禁品类需求**、产品类最强机会是什么。

然后按以下结构输出：

## 一、筛选统计
| 总帖子数 | 0级 | 1级 | 2级 | 3级 | 广告/重复 | 品类排除 |
|---|---|---|---|---|---|---|

## 一之二、被排除的品类（只列标题和理由）
| 帖子/需求 | 所属品类 | 排除理由 |
|---|---|---|
品类填写：化妆品 / 食品 / 医疗器械 / 药物 / 电子产品 / 衣服裤子鞋子帽子 / 液体与蜡类制剂。没有就写"无"。

## 二、类型分布
| 类型 | 条目数 | 独立帖子数 | 占比 | 说明 |
|---|---|---|---|---|
| 产品 | | | | |
| 非产品 | | | | |
| 存疑 | | | | |

## 三、产品需求（按需求强度排序，详细展开）
每条格式：
1. **需求陈述**：当{场景}时，{用户类型}希望{期望结果}，从而{最终目的}。
   - 等级：2级 / 3级（置信度：高/中/低）
   - 产品形态：App / 硬件 / 耗材 / 数据服务 / 内容产品 …（必须具体）
   - 判定理由：为什么产品能解决这个痛点（一句话）
   - 场景：… ｜ 用户类型：…
   - 痛点：… ｜ 后果：…
   - 现有替代方案：… ｜ 期望结果：…
   - 证据："原文引用"（作者 · 帖子标题）
   - 来源：帖子URL

若没有产品类需求，本节写"本批未发现产品类需求"。

## 四、非产品需求（紧凑表格，不要展开成长条目）
| 需求 | 细分类型 | 为什么不是产品机会 | 独立帖子数 | 帖子URL |
|---|---|---|---|---|

细分类型用：服务 / 信息 / 政策 / 价格 / 能力关系 / 低频。若某条"可产品化"（例如服务可配调度工具），在末列之后加一句简注。
若没有非产品类需求，写"无"。

## 五、存疑需求（可选，简短）
| 需求 | 存疑原因 | 补什么证据可判定 | 帖子URL |
|---|---|---|---|
若无则写"无"。

## 六、需求聚类
| 需求主题 | 类型 | 独立帖子数 | 独立评论数 | subreddit数 | 典型证据 | 反面证据 | 需求强度 | 待验证问题 |
|---|---|---|---|---|---|---|---|---|

## 七、机会建议
3-5 条，按优先级排序，**只从产品类需求里出**，每条注明依据的需求主题与独立帖子数。若产品类需求为零，则给 1-2 条"如何补齐证据"的建议。

## 八、说明
哪些是事实、哪些是推断、哪些是待验证假设；本批数据局限。

分批结果如下：

${notes}`;

// ---------------------------------------------------------------------------
// 全局相似产品榜单：跨越所有批次的商品文档做一次聚类。
// 单份文档里的榜单只看本批，用户要的是「全部历史里哪些产品被反复指向」。
// ---------------------------------------------------------------------------
const GLOBAL_RANKING_PROMPT = `你是跨境电商选品分析师。下面是从多批次 Reddit 需求分析中提取的**全部**商品条目，每条带有它所属的需求。

任务：把所有条目里的商品按"是不是同一类东西"归并，统计有多少条**不同的需求**指向它。

判断"相同或相似"：同一品类、同一用途、可互相替代。
- "无塑料口香糖" / "天然胶基口香糖" → 同一类
- "便携净水吸管" / "户外净水器" / "重力净水袋" → 同一类
- "婴儿辅食机" / "辅食研磨碗" → **不算**同一类（电动设备 vs 手动工具）

计数规则：
- 同一条需求里出现多次只算 1 次
- 不同需求（哪怕来自同一批次）指向同一类，才累加
- 只列指向次数 ≥ 2 的

严格输出 JSON，不要 markdown，不要解释：
{
  "ranking": [
    {
      "rank": 1,
      "category": "产品类别名（中文，可带括号说明形态）",
      "times": 指向次数,
      "needRefs": ["需求简述1", "需求简述2"],
      "batches": ["来源批次1", "来源批次2"],
      "keywords": "代表关键词，1-3个，用 / 分隔",
      "price": "常见价位区间，如 $15-60，不确定写 —",
      "insight": "一句话：为什么这类被反复指向"
    }
  ],
  "summary": "一到两句总结：哪些品类需求最集中，说明什么"
}

全部条目：
`;

export function buildGlobalRankingPayload(docs) {
  // docs: [{ name, needs: [{need, products:[{title,keyword}]}] }]
  const items = [];
  for (const d of docs) {
    for (const n of d.needs || []) {
      if (!n.products?.length) continue;
      for (const p of n.products) {
        // baby / maternal products are excluded at the analysis stage, but old
        // docs may still contain them — keep them out of the ranking too
        if (isExcludedCategory([n.need, p.title, p.keyword].join(' '))) continue;
        items.push({
          batch: d.name.replace(/\.products\.md$/, ''),
          need: n.need,
          product: p.title || '',
          keyword: p.keyword || '',
          price: p.price || '',
        });
      }
    }
  }
  return items;
}

// Cheap keyword guard mirroring the prompt-level exclusion rules. Used only to
// filter already-generated data, not to make decisions about new content.
const EXCLUDED_PATTERNS = [
  /婴儿|婴幼儿|宝宝|新生儿|孕[妇期]|孕妇|哺乳|奶瓶|吸管杯|尿布|纸尿裤|襁褓|睡袋|婴儿床|推车|安全座椅|背带|辅食|磨牙|奶粉|胎教|月子/,
  /\binfant\b|\btoddler\b|\bnewborn\b|\bpregnan|\bnursing\b|\bdiaper|\bstroller\b|\bcrib\b|baby\s+(bottle|food|formula|wipe|monitor|carrier|stroller|crib|bed|sleep|lotion|shampoo|powder|oil|thermometer|gate|spoon|bowl|toy)s?\b|(feeding|nursing)\s+bottle|sippy\s+cup/i,
  /化妆品|护肤|彩妆|香水|洗面奶|面膜/,
  /\bcosmetic|moisturizer|serum\b/i,
  // 服装鞋帽：排除衣服、裤子、鞋子、帽子本身。装饰品、家居配件、
  // 化妆工具等都不受影响。
  /(服饰|衣服|上衣|衬衫|T恤|卫衣|毛衣|外套|羽绒服|大衣|夹克|西服|连衣裙|裙子|旗袍|裤子|裤装|男裤|女裤|长裤|短裤|牛仔裤|运动裤|打底裤|内裤|泳衣|鞋子|球鞋|运动鞋|跑鞋|皮鞋|凉鞋|拖鞋|靴子|靴类|徒步靴|高筒靴|雪地靴|骑行靴|鞋类|帽子|帽类|棒球帽|鸭舌帽|渔夫帽|贝雷帽|毛线帽|遮阳帽|礼帽|男装|女装|成衣|[^架柜撑垫带钉]靴(?![盒架子])|靴子(?![架盒])|鞋(?![架柜垫带刷撑拔盒])(?<![楦])|帽(?![架盒箱绳扣夹撑檐兜]))/i,
  // 英文服装鞋帽：单复数都认；配件已在下面剥离（boot laces / hat strap 等）。
  // 注意 cap 只在帽类语境才排除：lens cap / bottle cap / trade cap 不算帽子。
  /\b(clothes|clothing|shirt|shirts|t-?shirt|t-?shirts|hoodie|hoodies|sweater|sweaters|jacket|jackets|coat|coats|dress|dresses|pants|trousers|jeans|shorts|shoes|shoe|sneakers|boots|boot|sandals|slippers|hats|hat|beanies|beanie|fedora|bra|bras|qipao|cheongsam|kimono|hanfu)\b/i,
  /\b(?<!lens\s)(?<!bottle\s)(?<!trade\s)(?<!shower\s)(caps|baseball\s+cap|hat\s+cap|newsboy\s+cap)\b/i,
  // 制剂类：液体、凝胶、喷雾、蜡。同样先剥掉器具词再判断。
  /(液体|液态|凝胶|喷雾剂|喷剂|涂层剂|抛光液|清洗液|清洁液|护理液|密封剂|封釉|镀膜|防变色涂层|芳香剂|空气清新剂|车蜡|地板蜡|木蜡|蜂蜡|石蜡|蜡块|蜡条|蜡片|蜡膏|抛光蜡|上光蜡|封体蜡)/,
  /\b(liquid|spray|coating|sealant|lotion|solution|concentrate|aerosol|serum|tincture|car\s+wax|floor\s+wax|wood\s+wax|bee\s*wax|beeswax|paraffin\s+wax|polishing\s+wax|paste\s+wax|wax\s+polish)\b/i,
];

// 这些词在标题里常是「材质/工艺描述」而非商品形态，判液体前先剥掉。
const LIQUID_FALSE_POSITIVE = /\b(protection|protective|anti-?rust|rust-?proof|corrosion|non-?stick|ceramic|powder|ptfe|titanium|diamond|nanocoating|coated|pvd)\s+coatings?\b|\bcoatings?\s+(for|against|on|with)\b/gi;

// 固体器具 / 含这些词的商品不按液体制剂排除（例如喷雾瓶、清洁刷、蜡炉）。
const LIQUID_ACCESSORY_ZH = /(瓶|罐装容器|喷雾瓶|喷壶|挤压瓶|分装瓶|清洁刷|刷子|抹布|海绵|拖把|喷头|喷嘴|漏斗|量杯|蜡炉|融蜡灯|融蜡器|蜡加热器|蜡印章)/g;
const LIQUID_ACCESSORY_EN = /\b(spray|pump|squeeze|dropper|applicator)\s*(bottle|bottles|container|head|nozzle|cap)\b|\b(brush|sponge|cloth|mop|funnel)\b|\bwax\s+(warmer|melter|heater|burner|seal|stamp|dispenser|mold|ring|rings)\b|\b(gel|ice)\s+(pack|packs|wrap|glove|gloves)\b/gi;

// 「衣物收纳袋 / 鞋架 / 鞋垫」这类是收纳、清洁、保养器具，不是衣服或鞋本身。
// 「帽绳 / 帽扣 / 帽夹 / 帽撑」是帽子的配件，不是帽子本身。
// 判断前先去掉这些词组，避免误杀。中文按「主体+配件」「配件+主体」两种语序都认。
const CLOTHING_ACCESSORY_ZH = /(?:衣物|衣服|裤子|裤|鞋子|靴子|鞋|帽|裙子|上衣)(?:收纳|架|柜|撑|垫|带|绳|扣|夹|刷|拔|凳|篮|袋|钩|环|夹子)|(?:帽子|鞋子|靴子|裤子)(?:架|盒|箱|柜|收纳)|(?:帽|鞋|衣|裤)(?:绳|扣|夹|带|垫|撑|刷|拔|钩|架|柜|袋|笼)|(?:下巴|防风|防丢|固定)(?:绳|带|扣|夹)/g;
const CLOTHING_ACCESSORY_EN = /\b(clothes?|clothing|pants?|shoes?|hats?|caps?|boots?|boot)\s+(rack|rail|hanger|organizer|storage|stand|box|bag|insert|insoles?|trees?|laces?|pads?|hook|strap|string|cord|band|clip|buckle|holder|cleaner|case|carrier|keeper)\b|\b(hat|cap|boot|shoe)\s+(chin\s+)?(strap|string|cord|clip|keeper|horn|cage)\b|\bchin\s+(strap|cord|string)\b|\bhat\s+(travel\s+)?(case|box|carrier|storage)\b|\b(holds?\s+\d+\s+hats?)\b/gi;

// 配件优先保留：这些商品名字里虽然带「帽 / 鞋 / 衣」，但本身是配件或器具，
// 不是衣服裤子鞋子帽子。命中就直接放行，不再走后面的排除判断。
const ACCESSORY_KEEP_ZH = /(下摆固定|衣领|袖扣|衣扣|皮带扣|衬衫固定|袜带|衣夹|鞋带|鞋垫|鞋撑|鞋刷|鞋拔|帽绳|帽扣|帽夹|帽撑|帽架|帽盒|帽箱|帽兜|帽檐|衣架|挂衣钩|鞋架|鞋柜|靴架|靴柜|洗衣袋|衣物收纳|表带|手链|项链|耳环|戒指|轮毂罩|拉链|拉链头|化妆刷|化妆棉|化妆镜|化妆收纳|美妆蛋|粉扑|收纳盒|收纳架|置物架|恢复服|防舔|伊丽莎白圈|(?:鞋|靴)(?:子)?(?:油|膏|养护|护理|磨合|加宽|修复|喷雾|保养))/;
const ACCESSORY_KEEP_EN = /\b(chin\s+(strap|cord|string)|makeup\s+(organizer|organizers|brush|brushes|bag|case|mirror|sponge|puff)|cosmetic\s+(organizer|brush|brushes|case|bag|mirror)|insole|insoles|orthotic|orthotics|shoe\s+stretchers?|boot\s+stretchers?|zipper\s+pulls?|watch\s+bands?|watch\s+straps?|hub\s*caps?|hubcaps?|wheel\s+covers?|server\s+rack|rack\s+screws?|shirt\s+(stays?|garters?|holders?|clips?)|sock\s+(garters?|holders?)|hat\s+(strap|clip|keeper|clips|cord|string|band|pin|holder|rack|box|case|carrier|organizer|storage)|hat\s+\w+\s+(clips?|straps?|keeper|clamp)|boot\s+laces?|shoe\s+laces?|shoelaces?|shoe\s+(trees?|pads?|horn|brush|rack|bag|box|organizer|storage|stand)|hat\s+(travel\s+)?(case|box|carrier))\b/i;

// 明确的「主体」词：即使同时出现配件词，也说明这个品类卖的是衣服/鞋/帽本身。
const STRONG_CLOTHING_SUBJECT = /(高筒靴|雪地靴|徒步靴|骑行靴|登山靴|工作靴|雨靴|长靴|短靴|靴类|牛仔裤|运动裤|打底裤|西裤|工装裤|休闲裤|裙子|连衣裙|旗袍|成衣|T恤|衬衫|卫衣|毛衣|羽绒服|大衣|夹克|外套|西装|内衣|文胸|\b(jeans|pants|trousers|shirts|t-?shirts|dresses|jackets)\b)/i;

// 配件/器具优先放行：以免「靴子架」「靴子养护工具」被上面主体词误伤。
const ACCESSORY_STRIP_BEFORE_SUBJECT = /(?:靴子|鞋子|帽子|裤子|衣服)(?:架|盒|箱|柜|收纳|撑|垫|带|油|膏|刷|喷雾|工具|养护|护理|磨合|加宽|修复)|(?:\S+)靴(?:架|盒|箱|柜)|(?:靴|鞋)(?:子)?(?:磨合|加宽|养护|护理|修复|撑|油)/g;

export function isExcludedCategory(text) {
  const raw = String(text || '');
  // 先剥掉「靴子架 / 靴子磨合工具」这类器具，再看是否命中明确服装主体。
  const subjectText = raw.replace(ACCESSORY_STRIP_BEFORE_SUBJECT, ' ');
  if (STRONG_CLOTHING_SUBJECT.test(subjectText)) return true;
  // 其余情况先认配件/器具：它们不是衣服裤子鞋子帽子本身。
  if (ACCESSORY_KEEP_ZH.test(raw) || ACCESSORY_KEEP_EN.test(raw)) return false;
  // 相机镜头遮光罩（Lens Hood）不是衣服上的帽子。
  const s = raw
    .replace(/lens\s+hoods?/gi, ' ')
    .replace(/aquarium\s+hoods?/gi, ' ')
    .replace(/range\s+hoods?/gi, ' ')
    .replace(LIQUID_FALSE_POSITIVE, ' ')
    .replace(/Clothing,?\s*Shoes\s*&?\s*Jewelry/gi, ' ')
    .replace(/Clothing\s*&\s*Closet\s*Storage/gi, ' ')
    .replace(CLOTHING_ACCESSORY_ZH, ' ')
    .replace(CLOTHING_ACCESSORY_EN, ' ')
    .replace(LIQUID_ACCESSORY_ZH, ' ')
    .replace(LIQUID_ACCESSORY_EN, ' ');
  return EXCLUDED_PATTERNS.some((re) => re.test(s));
}

// 按商品记录判断是否属于排除品类（标题/关键词/类目），可选带上所属需求文本。
// 市场验证、搜索趋势、运营计划都用这个，避免各处规则漂移。
export function isExcludedProductRecord(product, needText = '') {
  if (!product) return false;
  const text = [
    product.title, product.keyword, product.amazonCategory, product.categoryPath,
  ].filter(Boolean).join(' ');
  return isExcludedCategory(text);
}

export async function generateGlobalRanking(cfg, ai, docs) {
  const items = buildGlobalRankingPayload(docs);
  if (!items.length) return { ranking: [], summary: '还没有任何商品条目', total: 0 };

  // keep the payload bounded; the model only needs product + need + batch
  const compact = items.map((it) => ({
    b: it.batch.replace(/^reddit-threads-combined-/, '').slice(0, 28),
    n: String(it.need || '').slice(0, 60),
    p: String(it.product || '').slice(0, 90),
    k: it.keyword,
  }));

  const { content } = await chat(ai, [
    { role: 'system', content: '你是严谨的选品分析师，只输出合法 JSON。' },
    { role: 'user', content: GLOBAL_RANKING_PROMPT + JSON.stringify(compact) },
  ]);

  const s = content.trim().replace(/^```(?:json)?\s*/, '').replace(/```\s*$/, '');
  const data = JSON.parse(s.slice(s.indexOf('{'), s.lastIndexOf('}') + 1));
  const fresh = (data.ranking || []).map((r, i) => ({
    rank: Number(r.rank) || i + 1,
    category: r.category || '',
    times: Number(r.times) || 0,
    needRefs: Array.isArray(r.needRefs) ? r.needRefs : [],
    batches: Array.isArray(r.batches) ? r.batches : [],
    keywords: r.keywords || '',
    price: r.price || '',
    insight: r.insight || '',
  })).filter((r) => r.times >= 2 && r.category);

  // ---- accumulate into the persistent ranking ----
  // The list is meant to be a running tally: a category that shows up again in a
  // later batch gets its count bumped rather than replacing the old entry.
  const prev = await loadGlobalRanking(cfg) || { ranking: [], categoryIndex: {} };
  const byCat = new Map();
  for (const r of prev.ranking || []) {
    byCat.set(normalizeCategory(r.category), { ...r, needRefs: [...(r.needRefs || [])], batches: [...(r.batches || [])] });
  }

  let updated = 0;
  for (const r of fresh) {
    const key = normalizeCategory(r.category);
    const hit = findSimilar(byCat, r.category);
    if (hit) {
      // merge: keep the max of the two counts, union the refs/batches
      hit.times = Math.max(hit.times, r.times);
      for (const n of r.needRefs) if (!hit.needRefs.includes(n)) hit.needRefs.push(n);
      for (const b of r.batches) if (!hit.batches.includes(b)) hit.batches.push(b);
      if (!hit.keywords && r.keywords) hit.keywords = r.keywords;
      if ((!hit.price || hit.price === '—') && r.price) hit.price = r.price;
      if (r.insight) hit.insight = r.insight;
      hit.lastSeen = new Date().toLocaleString('zh-CN', { hour12: false });
      updated++;
    } else {
      const entry = { ...r, firstSeen: new Date().toLocaleString('zh-CN', { hour12: false }) };
      byCat.set(key, entry);
    }
  }

  const ranking = [...byCat.values()]
    .sort((a, b) => b.times - a.times)
    .map((r, i) => ({ ...r, rank: i + 1 }));

  const out = {
    generatedAt: new Date().toLocaleString('zh-CN', { hour12: false }),
    totalItems: items.length,
    totalDocs: docs.length,
    ranking,
    summary: data.summary || '',
    updatedThisRun: updated,
  };

  const file = await outPath(cfg, '', 'global-ranking.json');
  // 原子写：进程被杀/断电时半截文件会让历史积累全部丢失（读取端 parse 失败
  // 返回 null，下一次生成就失去了合并基准），所以先写临时文件再改名。
  const tmpFile = `${file}.tmp`;
  await fsp.writeFile(tmpFile, JSON.stringify(out, null, 2), 'utf8');
  await fsp.rename(tmpFile, file).catch(async () => { await fsp.writeFile(file, JSON.stringify(out, null, 2), 'utf8'); });
  return out;
}

// Normalise a category label so "便携净水器" and "便携净水装置（滤水吸管/净水器）"
// land in the same bucket.
export function normalizeCategory(s) {
  return String(s || '')
    .replace(/[（(][^）)]*[）)]/g, '')   // drop parenthetical form notes
    .replace(/[\s、，,\/\\·\-—_]+/g, '')
    .replace(/(替代品|类|设备|装置|产品|工具|用品|商品)$/g, '')
    .toLowerCase();
}

// The head noun of a category is what it actually *is*: 浴帘 / 净水器 / 口香糖.
// Modifiers ("防贴身", "加重", "便携") distinguish variants, not categories.
const STOP_WORDS = ['及', '和', '与', '配件', '套装', '组合', '相关', '采用', '材质', '含', '等',
  '设备', '装置', '产品', '用品', '工具', '类'];

export function coreCategory(s) {
  let t = String(s || '').replace(/[（(][^）)]*[）)]/g, '');   // drop parentheticals
  for (const w of STOP_WORDS) t = t.split(w).join(' ');
  t = t.replace(/[\s、，,\/\\·\-—_]+/g, ' ');
  // take the first substantial token: usually the head noun
  const tokens = t.split(' ').map((x) => x.trim()).filter((x) => x.length >= 2);
  return (tokens[0] || t.trim()).toLowerCase();
}

// Longest common substring length — a decent proxy for "same product family".
function lcsLen(a, b) {
  if (!a || !b) return 0;
  let best = 0;
  const prev = new Array(b.length + 1).fill(0);
  for (let i = 1; i <= a.length; i++) {
    let diag = 0;
    for (let j = 1; j <= b.length; j++) {
      const tmp = prev[j];
      prev[j] = a[i - 1] === b[j - 1] ? diag + 1 : 0;
      if (prev[j] > best) best = prev[j];
      diag = tmp;
    }
  }
  return best;
}

// Are two category labels the same product family?
// Sharing the head noun (>=2 chars of common substring covering most of the
// shorter head) is enough — "浴帘及配件" and "浴帘" both reduce to 浴帘.
export function sameCategory(a, b) {
  const na = normalizeCategory(a), nb = normalizeCategory(b);
  if (!na || !nb) return false;
  if (na === nb) return true;

  const ca = coreCategory(a), cb = coreCategory(b);
  if (ca === cb) return true;
  if (ca.includes(cb) || cb.includes(ca)) return Math.min(ca.length, cb.length) >= 2;

  // Chinese compound nouns put the head noun at the end (浴帘 / 口香糖 / 净水器).
  // Compare tails: the last 2-3 chars must match, and the shared run must be
  // substantial relative to the string.
  const tail = (s, n) => s.slice(-n);
  for (const n of [3, 2]) {
    const ta = tail(na, n), tb = tail(nb, n);
    if (ta === tb && ta.length === n) {
      // a 2-char shared tail is only convincing when both strings are short,
      // otherwise different modifiers could still share a generic suffix
      if (n === 3) return true;
      if (na.length <= 6 && nb.length <= 6) return true;
    }
  }

  // Fall back to a long shared run covering most of the shorter string. The run
  // must be a *suffix* of both, so 婴儿辅食机 / 婴儿辅食保鲜盒 do not merge.
  const l = lcsLen(na, nb);
  const shorter = Math.min(na.length, nb.length);
  if (shorter < 3) return false;
  if (l < Math.max(3, Math.ceil(shorter * 0.6))) return false;
  return na.endsWith(na.slice(-l)) && nb.endsWith(nb.slice(-l)) && na.slice(-l) === nb.slice(-l);
}

// Fuzzy match against existing buckets: share a long common prefix/substring.
function findSimilar(map, category) {
  for (const [k, v] of map) {
    if (!k) continue;
    if (sameCategory(category, v.category || k)) return v;
  }
  return null;
}

export async function loadGlobalRanking(cfg) {
  const file = findReport(cfg, 'global-ranking.json');
  if (!file) return null;
  try {
    const data = JSON.parse(await fsp.readFile(file, 'utf8'));
    // Older runs could produce near-duplicate buckets before the similarity
    // rules were tightened; collapse them on read so the panel never shows
    // "浴帘" three times.
    if (Array.isArray(data.ranking)) {
      // 榜单是历史缓存，规则收紧后必须重新过滤一遍，否则服装等已排除品类
      // 仍会挂在榜上。类别名、关键词、需求引用都要看。
      data.ranking = data.ranking.filter((r) => !isRankingBucketExcluded(r));
      data.ranking = dedupeRanking(data.ranking);
      data.totalItems = data.ranking.length;
    }
    return data;
  } catch { return null; }
}

// 榜单条目是否属于排除品类：看类别名 + 关键词 + 引用需求的文本。
function isRankingBucketExcluded(r) {
  const parts = [
    r.category, r.keywords, r.insight,
    ...(r.needRefs || []).map((n) => (typeof n === 'string' ? n : n?.need || '')),
  ].filter(Boolean).join(' ');
  return isExcludedCategory(parts);
}

// Merge buckets that describe the same product family, keeping the strongest
// signal (max times, union of refs/batches).
export function dedupeRanking(ranking) {
  const out = [];
  for (const r of ranking || []) {
    const hit = out.find((x) => sameCategory(x.category, r.category));
    if (!hit) { out.push({ ...r, needRefs: [...(r.needRefs || [])], batches: [...(r.batches || [])] }); continue; }
    hit.times = Math.max(hit.times, r.times);
    for (const n of r.needRefs || []) if (!hit.needRefs.includes(n)) hit.needRefs.push(n);
    for (const b of r.batches || []) if (!hit.batches.includes(b)) hit.batches.push(b);
    if (!hit.keywords && r.keywords) hit.keywords = r.keywords;
    if ((!hit.price || hit.price === '—') && r.price) hit.price = r.price;
    if (r.insight && r.insight.length > (hit.insight || '').length) hit.insight = r.insight;
    // keep the shorter, cleaner label
    if ((r.category || '').length < (hit.category || '').length) hit.category = r.category;
  }
  return out.sort((a, b) => b.times - a.times).map((r, i) => ({ ...r, rank: i + 1 }));
}
// ---------------------------------------------------------------------------
// 商品推测：把分析报告里的需求条目转成可到亚马逊搜索的具体商品 + 关键词。
// 与需求分析共用同一份模型配置（baseUrl / apiKey / model / session）。
// ---------------------------------------------------------------------------
const PRODUCT_PROMPT = `你是跨境电商选品研究员。用户会给你一份 Reddit 需求分析报告，里面是从真实讨论中提取的需求条目。

你的任务：把每条**需求**翻译成能在亚马逊上找到的商品，并给出可直接搜索的关键词。

【核心原则】
- 只依据报告里出现过的需求。不要发明报告里没有的需求。
- 判断"是否有具体商品"严格按下面的标准，拿不准就归到「无具体商品」，宁可保守。
- 关键词必须是亚马逊上真实存在的搜索词习惯：用英文、名词短语、2-4 个词，不要整句、不要中文、不要带引号或逗号。
- 不要输出任何购买链接、ASIN 或价格。

【有具体商品】必须同时满足：
1. 需求指向一类可以被单个商品（或单个商品的组合）解决的实体物品
2. 亚马逊上大概率有同类在售（耗材、工具、配件、设备、家居、个护等）
3. 能写出明确的英文搜索词，搜出来会是同一类东西

【禁售品类（硬性排除）】
以下品类即使需求成立，也一律归入「无具体商品」并注明"禁售品类"，不输出商品和关键词：
- 化妆品、护肤品、彩妆、香水、洗护发用品
- 食品、饮料、保健品、膳食补充剂、宠物食品
- 医疗器械、医用耗材、诊断设备、处方药、非处方药、疫苗
- 电子产品整机及含电子元件的配件：手机、平板、电脑、笔记本、显示器、耳机、音箱、相机、电视、游戏机、智能手表、充电器、数据线、存储卡、显卡等
- 服装与鞋类：衣服、裤子、鞋子、帽子（T 恤、衬衫、外套、裙子、牛仔裤、运动鞋、靴子、拖鞋、各类帽子等）
- 液体与蜡类制剂：瓶装/管装/罐装的液体涂层、抛光液、密封剂、清洁液、护理液、喷雾（按 oz/ml 计量），以及车蜡、地板蜡、木蜡、蜂蜡等蜡制品
- **婴儿与孕产相关的一切**：婴儿食品辅食、喂养用品（奶瓶、吸管杯、辅食机、研磨碗、辅食盒）、婴儿护理（尿布、湿巾、洗护）、婴儿睡眠（婴儿床、睡袋、襁褓）、婴儿出行（推车、安全座椅、背带）、婴儿玩具、孕妇用品、哺乳用品、婴儿监护设备

界限：不含电子元件的配件（手机壳、支架、收纳包、贴膜）可以保留；**成人**制作食物的工具（料理机、保鲜盒）可以保留，但婴儿辅食机、辅食盒要排除；不需医疗注册的普通器具（指甲剪、按摩球）可以保留；3 岁以上儿童用品（儿童书包、水杯）可以保留，0-3 岁婴幼儿及孕产妇用品一律排除；**不穿在身上的服饰配件**（鞋柜、衣架、衣物收纳袋、洗衣袋、鞋垫、鞋带、鞋撑、熨衣板、帽绳、帽扣、帽夹、帽架）可以保留，鞋、衣服、帽子本身排除；**盛放/喷洒/加热液体的器具**（喷壶、分装瓶、漏斗、量杯、清洁刷、海绵、蜡炉、融蜡器、蜡印章）可以保留，液体与蜡本身排除。

判断"是不是电子产品"的方法：问"这个商品主要卖的是电子功能，还是某个物理/化学/机械功能？"只有前者算。
- 算电子产品：笔记本、显示器、手机、耳机、音箱、相机、电视、游戏机、智能手表、充电器、数据线、LED 灯带、智能灯泡
- **不算**电子产品（应保留）：马桶冲洗器、手动研磨器、非电动喷枪、机械定时器、手机壳/支架/收纳包/贴膜、净水吸管（物理滤芯）、冰袋、凝胶降温手套、护具、温度计、保鲜盒、刀具、锅具、量具、驱鼠喷剂、清洁喷雾、奶瓶、餐具、辅食机

【无具体商品】属于以下任一情况：
- 服务（需上门或人工持续介入）
- 纯信息 / 知识 / 政策 / 价格诉求
- 需求太抽象，落不到具体品类
- 只与软件订阅、内容付费、社区运营相关（亚马逊搜不到）
- 需要定制工程或 B2B 认证设备，普通消费者买不到

【输出格式】
第一行严格输出：
【统计】有商品 N 条 | 无商品 M 条

然后输出两节：

## 一、有具体商品的

为每条需求输出一个块，格式固定：

### {序号}. {需求的一句话概括}
- **需求原文**：{报告里的需求陈述，原样引用}
- **推测商品**：{具体商品名，2-3 个候选，用 / 分隔}
- **商品品类**：{亚马逊类目路径，如 Home & Kitchen > Storage & Organization}
- **亚马逊关键词**：
  \`\`\`
  keyword one
  keyword two
  keyword three
  \`\`\`
  每个关键词单独一行，纯英文小写，2-4 个词，5-8 个
- **匹配理由**：{为什么这个商品能满足该需求，一句话}
- **搜索验证建议**：{搜到什么算命中 / 搜不到说明什么，一句话}
- **来源**：{帖子 URL}

## 二、无具体商品的

| 需求 | 原因 | 可能的替代方向 | 帖子URL |
|---|---|---|---|

「可能的替代方向」写非商品形态（服务、内容、SaaS 等），没有就写"—"。禁售品类的原因写"禁售品类（化妆品/食品/医疗器械/电子产品/衣服裤子鞋子帽子/液体与蜡类制剂）"。

## 三、相似产品榜单

把**所有条目提到的商品**按"是不是同一类东西"归并，统计每条需求指向它的次数。同一需求内重复出现只算一次；不同的需求指向同一个产品才算累加。

判断"相同或相似"：同一品类、同一用途、可互相替代。例如"无塑料口香糖"和"天然胶基口香糖"算一类；"便携净水吸管"和"户外净水器"算一类；"婴儿辅食机"和"辅食研磨碗"不算一类（一个是电动设备、一个是手动工具）。

按次数从高到低排序，输出：

| 排名 | 产品类别 | 指向次数 | 相关需求序号 | 代表关键词 | 常见价位 |
|---|---:|---|---|---|---|

- 「指向次数」= 有多少条**不同的需求**指向这个类别
- 「相关需求序号」填上面的需求序号，用逗号分隔
- 「代表关键词」从这里出现过的关键词里挑 1-3 个
- 只列次数 ≥2 的；若没有次数 ≥2 的，写"本批次没有多个需求指向同一产品"

紧接着再写一句总结：哪些品类被反复提到、说明什么（例如说明这类需求在讨论里普遍存在）。

【硬性要求】
- 关键词不要重复，跨条目去重。
- 每条都必须能追溯到报告里的需求，不要新增需求。
- 报告里没有 URL 的条目，「来源」写"—"。
- 篇幅从简，不要营销话术。`;

const PRODUCT_SYNTHESIS = (reportBody) => `下面是一份 Reddit 需求分析报告。请把其中的需求条目转成具体商品和亚马逊搜索关键词。

${PRODUCT_PROMPT}

需求分析报告全文如下：

${reportBody}`;


const ALLOWED_MODELS = new Set(['deepseek-v4.1-flash', 'glm-5.3-flash']);

export function isAllowedModel(model) {
  return ALLOWED_MODELS.has(String(model || '').trim());
}

function assertAllowedModel(model) {
  if (!isAllowedModel(model)) {
    throw new Error(`模型「${String(model || '')}」不在白名单中；仅允许 deepseek-v4.1-flash 与 glm-5.3-flash。`);
  }
}

const DEFAULTS = {
  baseUrl: '',
  apiKey: '',
  model: '',
  // optional second model: analysis workers rotate between the two so two
  // documents never queue behind the same upstream model
  model2: '',
  model2Enabled: false,
  model3: '',
  model3Enabled: false,
  // how many consecutive documents the primary model takes before the
  // secondary gets one (2 = primary 2 : secondary 1)
  modelWeight: 2,
  fallbackModels: [],
  autoFallback: false,
  prompt: DEFAULT_PROMPT,
  productPrompt: PRODUCT_PROMPT,
  extraHeaders: '',
  sessionId: '',
  temperature: 0.3,
  batchChars: 60000,
  maxThreadsPerBatch: 4,
  timeoutSeconds: 300,
};

const configFile = (cfg) => path.join(path.dirname(cfg.stateFile), 'ai-config.json');
export const analysisDir = (cfg) => path.join(cfg.reportDir, 'ai-analysis'); // legacy flat path

export async function loadAiConfig(cfg) {
  let raw = {};
  try {
    const text = (await fsp.readFile(configFile(cfg), 'utf8')).replace(/^﻿/, '');
    raw = JSON.parse(text);
  } catch {}
  const cfgOut = { ...DEFAULTS, ...raw };
  // coerce numeric fields read from disk (a hand-edited or bad value must not
  // poison the request body)
  for (const [k, def, min, max] of [
    ['temperature', 0.3, 0, 2],
    ['batchChars', 60000, 2000, 500000],
    ['maxThreadsPerBatch', 4, 1, 50],
    ['modelWeight', 2, 1, 10],
    ['timeoutSeconds', 300, 30, 3600],
  ]) {
    const n = Number(cfgOut[k]);
    cfgOut[k] = Number.isFinite(n) ? Math.min(max, Math.max(min, n)) : def;
  }
  if (typeof cfgOut.prompt !== 'string' || !cfgOut.prompt.trim()) cfgOut.prompt = DEFAULT_PROMPT;
  if (typeof cfgOut.productPrompt !== 'string' || !cfgOut.productPrompt.trim()) cfgOut.productPrompt = PRODUCT_PROMPT;
  if (!Array.isArray(cfgOut.fallbackModels)) cfgOut.fallbackModels = [];
  cfgOut.model = isAllowedModel(cfgOut.model) ? cfgOut.model : '';
  cfgOut.model2 = isAllowedModel(cfgOut.model2) ? cfgOut.model2 : '';
  cfgOut.model3 = isAllowedModel(cfgOut.model3) ? cfgOut.model3 : '';
  cfgOut.fallbackModels = [];
  cfgOut.autoFallback = false;
  if (!cfgOut.model2) cfgOut.model2Enabled = false;
  if (!cfgOut.model3) cfgOut.model3Enabled = false;

  return cfgOut;
}

// GET /v1/models on the relay — used to build the fallback chain.
export async function discoverModels(ai) {
  const base = String(ai.baseUrl || '').replace(/\/+$/, '');
  const res = await fetch(`${base}/models`, {
    headers: buildHeaders(ai),
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) throw new Error(`models HTTP ${res.status}`);
  const j = await res.json();
  return (j.data || []).map((m) => m.id).filter(Boolean);
}

export async function saveAiConfig(cfg, patch) {
  const cur = await loadAiConfig(cfg);
  const next = { ...cur };
  for (const k of ['baseUrl', 'apiKey', 'model', 'model2', 'model3', 'prompt', 'productPrompt', 'extraHeaders']) {
    if (patch[k] != null) next[k] = String(patch[k]);
  }
  if (!isAllowedModel(next.model)) throw new Error('主模型仅允许 deepseek-v4.1-flash 或 glm-5.3-flash');
  for (const k of ['model2', 'model3']) {
    if (next[k] && !isAllowedModel(next[k])) throw new Error(`副模型 ${k} 仅允许 deepseek-v4.1-flash 或 glm-5.3-flash`);
    if (next[k] && (next[k] === next.model || next[k] === next.model2 && k === 'model3')) next[k] = '';
  }
  next.fallbackModels = [];
  next.autoFallback = false;
  if (patch.model2Enabled != null) next.model2Enabled = !!patch.model2Enabled;
  if (patch.model3Enabled != null) next.model3Enabled = !!patch.model3Enabled;
  if (!next.model2) next.model2Enabled = false;
  if (!next.model3) next.model3Enabled = false;
  // numeric fields: ignore junk instead of storing NaN / non-numbers
  const num = (v, def, min, max) => {
    if (v == null || v === '') return def;
    const n = Number(v);
    if (!Number.isFinite(n)) return def;
    return Math.min(max, Math.max(min, n));
  };
  if (patch.temperature != null) next.temperature = num(patch.temperature, 0.3, 0, 2);
  if (patch.batchChars != null) next.batchChars = num(patch.batchChars, 60000, 2000, 500000);
  if (patch.maxThreadsPerBatch != null) next.maxThreadsPerBatch = num(patch.maxThreadsPerBatch, 4, 1, 50);
  if (patch.modelWeight != null) next.modelWeight = num(patch.modelWeight, 2, 1, 10);
  if (patch.timeoutSeconds != null) next.timeoutSeconds = num(patch.timeoutSeconds, 300, 30, 3600);
  if (patch.sessionId != null) next.sessionId = String(patch.sessionId).trim();
  if (!next.sessionId) next.sessionId = newSessionId();
  if (patch.clearKey) next.apiKey = '';
  else if (typeof patch.apiKey === 'string' && patch.apiKey.trim()) next.apiKey = patch.apiKey.trim();
  await fsp.mkdir(path.dirname(configFile(cfg)), { recursive: true });
  // atomic write: a crash mid-write would otherwise lose the API key
  const tmp = `${configFile(cfg)}.tmp`;
  await fsp.writeFile(tmp, JSON.stringify(next, null, 2), 'utf8');
  await fsp.rename(tmp, configFile(cfg));
  return next;
}

export function publicAiConfig(ai) {
  const key = ai.apiKey || '';
  return {
    baseUrl: ai.baseUrl,
    model: ai.model,
    model2: ai.model2,
    model2Enabled: !!ai.model2Enabled,
    modelWeight: ai.modelWeight,
    prompt: ai.prompt,
    productPrompt: ai.productPrompt,
    extraHeaders: ai.extraHeaders,
    sessionId: ai.sessionId,
    temperature: ai.temperature,
    batchChars: ai.batchChars,
    maxThreadsPerBatch: ai.maxThreadsPerBatch,
    timeoutSeconds: ai.timeoutSeconds,
    apiKeySet: !!key,
    apiKeyHint: key ? `****${key.slice(-4)}` : '',
  };
}

// A copy of the config pinned to one specific model. Used by the analysis
// workers to spread documents across the primary and secondary models.
export function withModel(ai, model) {
  if (!model) return ai;
  assertAllowedModel(model);
  return { ...ai, model };
}

// The models available for parallel document analysis. Falls back to the single
// primary model when the secondary is disabled or empty.
export function analysisModels(ai) {
  const list = [ai.model, ...(ai.model2Enabled ? [ai.model2] : []), ...(ai.model3Enabled ? [ai.model3] : [])]
    .filter((model, i, all) => isAllowedModel(model) && all.indexOf(model) === i);
  return list;
}

// Weighted rotation: the primary model takes the bulk of the work and the
// secondary models fill in, so a slower secondary does not become the bottleneck.
// Weight comes from the measured relative speed (primary:secondary).
export function buildModelSchedule(ai) {
  const models = analysisModels(ai);
  if (models.length < 2) return models;
  const w = Math.max(1, Math.min(10, Number(ai.modelWeight) || 2));
  const schedule = [];
  for (let i = 0; i < w; i++) schedule.push(ai.model);      // primary x w
  for (const extra of [ai.model2, ai.model3]) {
    if (extra && extra !== ai.model && analysisModels(ai).includes(extra)) schedule.push(extra);
  }
  return schedule;
}

export function pickModelForTurn(ai, turn) {
  const allowed = buildModelSchedule(ai).filter(isAllowedModel);
  if (!allowed.length) throw new Error('未配置白名单中的模型');
  const schedule = allowed.filter((model) => !isDead(model));
  return (schedule.length ? schedule : allowed)[turn % (schedule.length || allowed.length)];
}

function chatUrl(baseUrl) {
  const b = String(baseUrl || '').replace(/\/+$/, '');
  return /\/chat\/completions$/i.test(b) ? b : `${b}/chat/completions`;
}

function newSessionId() {
  return 'ses_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
}

// Parse "Key: Value" lines (or a JSON object) into a header map.
function parseHeaders(text) {
  const out = {};
  const s = String(text || '').trim();
  if (!s) return out;
  if (s.startsWith('{')) {
    try {
      const o = JSON.parse(s);
      for (const [k, v] of Object.entries(o)) out[String(k)] = String(v);
      return out;
    } catch {}
  }
  for (const line of s.split(/\r?\n/)) {
    const i = line.indexOf(':');
    if (i <= 0) continue;
    const k = line.slice(0, i).trim();
    const v = line.slice(i + 1).trim();
    if (k) out[k] = v;
  }
  return out;
}

function buildHeaders(ai) {
  const h = {
    'content-type': 'application/json',
    authorization: `Bearer ${ai.apiKey || ''}`,
  };
  // A stable session id — some relays (e.g. opencode-style gateways) require it
  // to route requests and return 400 MissingSessionID without it.
  if (ai.sessionId) h['x-opencode-session'] = ai.sessionId;
  return { ...h, ...parseHeaders(ai.extraHeaders) };
}

// Models that recently returned a quota/missing error, with an expiry time.
// Skipping them avoids paying the 429 round-trip on every single call.
const DEAD_MODELS = new Map(); // model -> expiresAt (ms)
const DEAD_TTL = 10 * 60 * 1000; // retry a dead model after 10 minutes

function isDead(model) {
  const exp = DEAD_MODELS.get(model);
  if (!exp) return false;
  if (Date.now() > exp) { DEAD_MODELS.delete(model); return false; }
  return true;
}
function markDead(model, msg) {
  // honour an explicit reset hint in the error text when present
  let ttl = DEAD_TTL;
  const m = /(\d{1,2}):(\d{2}):(\d{2})/.exec(msg);
  if (/重置|reset/i.test(msg) && m) ttl = DEAD_TTL; // still cap at 10 min; recheck later
  DEAD_MODELS.set(model, Date.now() + ttl);
}

async function chat(ai, messages) {
  if (!ai.baseUrl) throw new Error('未配置模型地址（Base URL）');
  if (!ai.model) throw new Error('未配置模型');
  assertAllowedModel(ai.model);

  const chain = [ai.model, ...(ai.fallbackModels || [])]
    .filter((model, i, all) => isAllowedModel(model) && all.indexOf(model) === i);
  if (!chain.length) throw new Error('没有配置白名单内可用模型');
  const ordered = [
    ...chain.filter((model) => !isDead(model)),
    ...chain.filter((model) => isDead(model)),
  ];
  let lastErr = null;
  for (const model of ordered) {
    assertAllowedModel(model);
    try {
      return await chatOnce({ ...ai, model }, messages);
    } catch (e) {
      lastErr = e;
      const msg = String(e.message || e);
      const shouldFallback = /429|额度|usage limit|quota|exceeded|没有权限|not found|not.*exist|No available channel|503|502|model.*not/i.test(msg);
      if (shouldFallback) markDead(model, msg);
      if (!shouldFallback) throw e;
    }
  }
  throw lastErr || new Error('白名单内模型调用失败');
}

async function chatOnce(ai, messages) {
  assertAllowedModel(ai.model);
  const url = chatUrl(ai.baseUrl);
  const timeoutMs = Math.max(30, Number(ai.timeoutSeconds) || 300) * 1000;

  let lastErr;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: buildHeaders(ai),
        body: JSON.stringify({
          model: ai.model,
          messages,
          temperature: Number(ai.temperature ?? 0.3),
          stream: false,
        }),
        signal: AbortSignal.timeout(timeoutMs),
      });
      const text = await res.text();
      if (!res.ok) {
        let detail = text;
        try {
          const j = JSON.parse(text);
          detail = j?.error?.message || j?.message || j?.error || text;
          if (typeof detail !== 'string') detail = JSON.stringify(detail);
        } catch {}
        const hint = res.status === 429
          ? '（通常是账号额度/频率限制，请检查中转的用量或稍后重试）'
          : res.status === 401 || res.status === 403
            ? '（API Key 无效或无权限）'
            : '';
        const err = new Error(`模型接口 HTTP ${res.status}: ${detail.slice(0, 240)}${hint}`);
        // A 503 "no available channel" or a model-not-found means retrying the
        // same model is pointless — fail fast so the caller can switch models.
        const modelDead = /No available channel|model.*not.*(exist|found)/i.test(detail);
        const retryable = !modelDead && (res.status === 429 || res.status >= 500);
        if (retryable && attempt < 2) {
          const wait = res.status === 429 ? 15000 * (attempt + 1) : 5000 * (attempt + 1);
          await new Promise((r) => setTimeout(r, wait));
          lastErr = err;
          continue;
        }
        throw err;
      }
      let j;
      try { j = JSON.parse(text); } catch {
        throw new Error('模型返回的不是 JSON: ' + text.slice(0, 200));
      }
      const content = j.choices?.[0]?.message?.content;
      if (typeof content !== 'string' || !content.trim()) {
        throw new Error('模型返回为空: ' + text.slice(0, 200));
      }
      return { content, usage: j.usage || null };
    } catch (e) {
      lastErr = e;
      const retryable = /timeout|aborted|ECONNRESET|fetch failed|UND_ERR/i.test(String(e.message || e));
      if (retryable && attempt < 2) {
        await new Promise((r) => setTimeout(r, 5000 * (attempt + 1)));
        continue;
      }
      throw e;
    }
  }
  throw lastErr;
}

export async function testAi(ai) {
  const { content } = await chat(ai, [
    { role: 'system', content: '你是一个连通性测试助手。' },
    { role: 'user', content: '只回复两个字：可用' },
  ]);
  return { ok: true, reply: content.trim().slice(0, 200) };
}

// --- document splitting ----------------------------------------------------
export function splitThreads(markdown) {
  return markdown
    .split(/\n---\n/)
    .map((b) => b.trim())
    .filter((b) => /^##\s+\S/.test(b));
}

function packBatches(threads, { batchChars, maxThreads }) {
  const batches = [];
  let cur = [];
  let size = 0;
  const flush = () => { if (cur.length) { batches.push(cur); cur = []; size = 0; } };
  for (const t of threads) {
    // Thread count is the primary limit; the char budget only forces an early
    // break once we already have at least a couple of threads (a single longer
    // thread must never become its own batch of one).
    const overCount = cur.length >= maxThreads;
    const overChars = cur.length >= Math.max(2, Math.ceil(maxThreads / 2)) && size + t.length > batchChars;
    if (cur.length && (overCount || overChars)) flush();
    cur.push(t);
    size += t.length;
  }
  flush();
  return batches;
}

// One analysis report per combined document.
export function reportNameFor(docName) {
  return docName.replace(/\.md$/i, '') + '.analysis.md';
}

export async function findReportFor(cfg, combinedName) {
  const name = reportNameFor(combinedName);
  const file = findReport(cfg, name, 'ai-analysis');
  if (!file) return null;
  const st = await fsp.stat(file);
  return { name, size: st.size, mtime: st.mtimeMs };
}

// Read the verdict marker the synthesis pass was asked to emit.
export function parseVerdict(text) {
  const head = String(text || '').slice(0, 6000);
  const m = /【结论】\s*(有需求|无需求)/.exec(head);
  if (m) return m[1] === '有需求' ? 'has' : 'none';
  return 'unknown';
}

// Which kind of need dominates: product / nonproduct / mixed / unknown.
export function parseDominant(text) {
  const head = String(text || '').slice(0, 6000);
  const line = (head.match(/【类型】[^\n]*/) || [])[0] || '';
  if (!line) return { dominant: 'unknown', counts: {} };
  const m = /主导[：:]\s*(产品|非产品|混合|无)/.exec(line);
  const counts = {};
  for (const key of ['产品', '非产品', '存疑', '混合']) {
    const c = new RegExp(`${key}\\s*(\\d+)\\s*条`).exec(line);
    if (c) counts[key] = Number(c[1]);
  }
  let dominant = m ? { 产品: 'product', 非产品: 'nonproduct', 混合: 'mixed', 无: 'none' }[m[1]] : 'unknown';
  // fall back to counts if the model omitted the 主导 word
  if (dominant === 'unknown' && (counts.产品 != null || counts.非产品 != null)) {
    const p = counts.产品 || 0, n = counts.非产品 || 0;
    dominant = p > n ? 'product' : n > p ? 'nonproduct' : p ? 'mixed' : 'none';
  }
  return { dominant, counts };
}

// Only 2/3-level signals count; used for the pool/report badges.
export function hasSignals(text) {
  return parseVerdict(text) === 'has';
}

export async function listAnalysisReports(cfg) {
  const files = listKindFiles(cfg, 'ai-analysis', (f) => f.endsWith('.analysis.md'));
  const out = [];
  for (const file of files) {
    const f = path.basename(file);
    const st = await fsp.stat(file);
    let source = '';
    let verdict = 'unknown';
    let dominant = 'unknown';
    let counts = {};
    try {
      const text = await fsp.readFile(file, 'utf8');
      const head = text.slice(0, 1400);
      source = (head.match(/^source:\s*(.+)$/m) || [])[1]?.trim() || '';
      verdict = (head.match(/^verdict:\s*(\w+)$/m) || [])[1]?.trim() || parseVerdict(text);
      const dom = (head.match(/^dominant:\s*(\w+)$/m) || [])[1]?.trim();
      if (dom) dominant = dom;
      else dominant = parseDominant(text).dominant;
      const parsed = parseDominant(text);
      counts = parsed.counts;
    } catch {}
    out.push({ name: f, size: st.size, mtime: st.mtimeMs, source, verdict, dominant, counts });
  }
  return out.sort((a, b) => b.mtime - a.mtime);
}

// Combined docs that do NOT yet have an analysis report.
export async function listAnalysisPool(cfg) {
  const reports = await listAnalysisReports(cfg);
  const analyzed = new Set(reports.map((r) => r.source || r.name.replace(/\.analysis\.md$/i, '.md')));
  const files = listRootFiles(cfg, (f) => /^reddit-threads-combined-.*\.md$/.test(f) && !/\.analysis\.md$/.test(f));
  const out = [];
  for (const abs of files) {
    const f = path.basename(abs);
    if (analyzed.has(f)) continue;
    const st = await fsp.stat(abs);
    out.push({ name: f, size: st.size, mtime: st.mtimeMs });
  }
  return out.sort((a, b) => b.mtime - a.mtime);
}

export async function deleteAnalysisReport(cfg, reportName) {
  const name = path.basename(reportName);
  if (!/\.analysis\.md$/i.test(name)) throw new Error('无效的报告名');
  const file = findReport(cfg, name, 'ai-analysis');
  if (!file) throw new Error('报告不存在');
  await fsp.unlink(file);
}

export function aiStatusTemplate() {
  return {
    running: false,
    phase: 'idle',
    message: '空闲',
    docIndex: 0,
    docTotal: 0,
    batchIndex: 0,
    batchTotal: 0,
    lastError: null,
    lastResults: null,
  };
}

// Analyze one combined doc: per-batch extraction, then a synthesis pass.
export async function analyzeDocument(cfg, ai, combinedName, { onProgress = () => {} } = {}) {
  const srcPath = findReport(cfg, combinedName);
  if (!srcPath) throw new Error(`找不到汇总文档 ${combinedName}`);
  const markdown = await fsp.readFile(srcPath, 'utf8');
  const threads = splitThreads(markdown);
  if (!threads.length) throw new Error(`${combinedName} 里没有解析到帖子`);

  const batches = packBatches(threads, {
    batchChars: Math.max(4000, Number(ai.batchChars) || 20000),
    maxThreads: Math.max(1, Number(ai.maxThreadsPerBatch) || 4),
  });

  const notes = [];
  const usages = [];
  for (let i = 0; i < batches.length; i++) {
    onProgress({ phase: 'batch', batchIndex: i + 1, batchTotal: batches.length });
    const user = `以下是一些 Reddit 帖子（第 ${i + 1}/${batches.length} 批，共 ${batches[i].length} 条）：
请按阶段一给每条帖子打分定级，再对 2/3 级信号做阶段二提取和阶段二点五的产品性判定。**每条证据都必须带上该帖子的 URL**（原样抄录），没有 URL 的证据视为无效。

本批每条需求请附这三行：
- 类型：产品（形态：…）/ 非产品（细分：服务|信息|政策|价格|能力关系|低频）/ 存疑
- 判定理由：一句话
- 独立帖子：该需求涉及的帖子数

${batches[i].join('\n\n---\n\n')}`;
    const { content, usage } = await chat(ai, [
      { role: 'system', content: ai.prompt },
      { role: 'user', content: user },
    ]);
    notes.push(`### 第 ${i + 1} 批（${batches[i].length} 条）

> 本批帖子 URL 清单（引用证据时请从中选择）：
${batches[i].map((t) => '- ' + ((t.match(/\*\*URL:\*\*\s*(\S+)/) || [])[1] || '(无)')).join('\n')}

${content.trim()}`);
    if (usage) usages.push(usage);
    await new Promise((r) => setTimeout(r, 800));
  }

  onProgress({ phase: 'synthesis', batchIndex: batches.length, batchTotal: batches.length });
  let synthContent;
  let synthError = '';
  try {
    const synth = await chat(ai, [
    { role: 'system', content: ai.prompt },
    {
      role: 'user',
      content: SYNTHESIS_INSTRUCTION(notes.join('\n\n')),
    },
  ]);
    synthContent = synth.content.trim();
    if (synth.usage) usages.push(synth.usage);
  } catch (e) {
    synthError = String(e.message || e);
    log('汇总阶段失败，保留分批结果：' + synthError);
  }

  const tokens = usages.reduce(
    (acc, u) => ({
      prompt: acc.prompt + (u.prompt_tokens ?? u.input_tokens ?? 0),
      completion: acc.completion + (u.completion_tokens ?? u.output_tokens ?? 0),
    }),
    { prompt: 0, completion: 0 },
  );

  const at = new Date().toLocaleString('zh-CN', { hour12: false });
  const verdict = parseVerdict(synthContent || '');
  const { dominant } = parseDominant(synthContent || '');
  const verdictLabel = verdict === 'has' ? '有需求' : verdict === 'none' ? '无需求' : '未判定';
  const domLabel = { product: '产品', nonproduct: '非产品', mixed: '混合', none: '无', unknown: '未分类' }[dominant];
  // Keep the model's marker lines visible at the top but strip nothing else.
  const body = (synthContent || `> ⚠️ 汇总阶段失败，以下是逐批分析结果。错误：${synthError}`).trim();
  const header = [
    `<!-- ai-analysis`,
    `source: ${combinedName}`,
    `verdict: ${verdict}`,
    `dominant: ${dominant}`,
    `model: ${ai.model}`,
    `baseUrl: ${ai.baseUrl}`,
    `generatedAt: ${at}`,
    `threads: ${threads.length}`,
    `batches: ${batches.length}`,
    `tokensPrompt: ${tokens.prompt}`,
    `tokensCompletion: ${tokens.completion}`,
    `-->`,
    '',
    `> 来源文档：${combinedName} · 模型：${ai.model} · 生成时间：${at} · 帖子 ${threads.length} 条 · 分 ${batches.length} 批`,
    '',
    `## 【结论】${verdictLabel}`,
    '',
    `**类型主导：${domLabel}**`,
    '',
    body.trim(),
    '',
    '---',
    '',
    '## 附：分批分析原文',
    '',
    notes.join('\n\n'),
    '',
  ].join('\n');

  const name = reportNameFor(combinedName);
  const reportPath = await outPath(cfg, 'ai-analysis', name);
  await fsp.writeFile(reportPath, header, 'utf8');

  return { name, threads: threads.length, batches: batches.length, tokens, model: ai.model, source: combinedName };
}

export async function analyzeDocs(cfg, ai, docNames, { onProgress = () => {} } = {}) {
  const results = [];
  const total = docNames.length;
  for (let i = 0; i < docNames.length; i++) {
    onProgress({ phase: 'document', docIndex: i + 1, docTotal: total, doc: docNames[i] });
    log(`AI 分析：${docNames[i]}`);
    try {
      const r = await analyzeDocument(cfg, ai, docNames[i], {
        onProgress: (p) => onProgress({ ...p, docIndex: i + 1, docTotal: total, doc: docNames[i] }),
      });
      results.push({ ...r, ok: true });
    } catch (e) {
      results.push({ source: docNames[i], ok: false, error: String(e.message || e) });
    }
  }
  onProgress({ phase: 'done', docIndex: total, docTotal: total });
  return results;
}

export { DEFAULT_PROMPT, PRODUCT_PROMPT, chat };

// ---------------------------------------------------------------------------
// 商品推测 runner
// ---------------------------------------------------------------------------
export const productDir = (cfg) => path.join(cfg.reportDir, 'product-guess');

export function productNameFor(reportName) {
  return reportName.replace(/\.analysis\.md$/i, '') + '.products.md';
}

export function productStatusTemplate() {
  return {
    running: false,
    phase: 'idle',
    message: '空闲',
    docIndex: 0,
    docTotal: 0,
    lastError: null,
    lastResults: null,
  };
}

export function parseProductStats(text) {
  const m = /【统计】\s*有商品\s*(\d+)\s*条\s*\|\s*无商品\s*(\d+)\s*条/.exec(String(text || '').slice(0, 2000));
  if (!m) return { withProduct: null, without: null };
  return { withProduct: Number(m[1]), without: Number(m[2]) };
}

// Pull the "相似产品榜单" table out of a product doc so the panel can render
// it as a ranked list instead of a markdown table.
export function parseProductRanking(markdown) {
  const text = String(markdown || '');
  const start = text.indexOf('## 三、相似产品榜单');
  if (start < 0) return [];
  const body = text.slice(start + '## 三、相似产品榜单'.length).split(/\n##\s/)[0];
  const rows = [];
  for (const line of body.split('\n')) {
    const t = line.trim();
    if (!/^\|/.test(t)) continue;
    if (/^\|[\s:\-|]+\|$/.test(t)) continue;
    const cells = t.replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
    if (!cells.length) continue;
    if (/^(排名|产品类别)$/.test(cells[0])) continue;
    const times = Number(String(cells[2] || '').replace(/[^\d]/g, ''));
    if (!Number.isFinite(times) || !times) continue;
    rows.push({
      rank: Number(String(cells[0]).replace(/[^\d]/g, '')) || rows.length + 1,
      category: cells[1] || '',
      times,
      needs: String(cells[3] || '').split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
      keywords: cells[4] || '',
      price: cells[5] || '',
    });
  }
  return rows.sort((a, b) => b.times - a.times);
}

// Analyze one report: feed its needs to the model and write a product doc.
export async function guessProducts(cfg, ai, reportName, { onProgress = () => {} } = {}) {
  const src = findReport(cfg, reportName, 'ai-analysis');
  if (!src) throw new Error(`找不到分析报告 ${reportName}`);
  const raw = await fsp.readFile(src, 'utf8');
  // drop the appendixed per-batch dump; it doubles cost and adds nothing here
  const body = raw.split('\n## 附：分批分析原文')[0].trim();
  if (!/##\s*[一二三四五]/.test(body)) throw new Error(`${reportName} 结构不完整，可能不是分析报告`);

  const prompt = ai.productPrompt || PRODUCT_PROMPT;
  onProgress({ phase: 'guessing', doc: reportName, docIndex: 1, docTotal: 1 });
  const { content, usage } = await chat(ai, [
    { role: 'system', content: prompt },
    { role: 'user', content: `下面是一份 Reddit 需求分析报告，请把其中的需求条目转成具体商品和亚马逊搜索关键词。\n\n${body}` },
  ]);

  const stats = parseProductStats(content);
  const at = new Date().toLocaleString('zh-CN', { hour12: false });
  const out = [
    `<!-- ai-products`,
    `source: ${reportName}`,
    `withProduct: ${stats.withProduct ?? 'unknown'}`,
    `without: ${stats.without ?? 'unknown'}`,
    `model: ${ai.model}`,
    `generatedAt: ${at}`,
    `tokensPrompt: ${usage?.prompt_tokens ?? usage?.input_tokens ?? 0}`,
    `tokensCompletion: ${usage?.completion_tokens ?? usage?.output_tokens ?? 0}`,
    `-->`,
    '',
    `> 来源分析报告：${reportName} · 模型：${ai.model} · 生成时间：${at}`,
    '',
    content.trim(),
    '',
  ].join('\n');

  const name = productNameFor(reportName);
  await fsp.writeFile(await outPath(cfg, 'product-guess', name), out, 'utf8');
  return { name, source: reportName, ...stats, model: ai.model };
}

export async function guessProductsForDocs(cfg, ai, reportNames, { onProgress = () => {} } = {}) {
  const results = [];
  for (let i = 0; i < reportNames.length; i++) {
    const r = reportNames[i];
    onProgress({ phase: 'guessing', doc: r, docIndex: i + 1, docTotal: reportNames.length });
    try {
      results.push({ ...(await guessProducts(cfg, ai, r)), ok: true });
    } catch (e) {
      results.push({ source: r, ok: false, error: String(e.message || e) });
    }
  }
  onProgress({ phase: 'done', docIndex: reportNames.length, docTotal: reportNames.length });
  return results;
}

export async function listProductDocs(cfg) {
  const files = listKindFiles(cfg, 'product-guess', (f) => f.endsWith('.products.md'));
  const out = [];
  for (const file of files) {
    const f = path.basename(file);
    const st = await fsp.stat(file);
    let source = '';
    let withProduct = null;
    let without = null;
    try {
      const head = (await fsp.readFile(file, 'utf8')).slice(0, 800);
      source = (head.match(/^source:\s*(.+)$/m) || [])[1]?.trim() || '';
      const w = (head.match(/^withProduct:\s*(\w+)$/m) || [])[1];
      const wo = (head.match(/^without:\s*(\w+)$/m) || [])[1];
      withProduct = w && w !== 'unknown' ? Number(w) : null;
      without = wo && wo !== 'unknown' ? Number(wo) : null;
    } catch {}
    out.push({ name: f, size: st.size, mtime: st.mtimeMs, source, withProduct, without });
  }
  return out.sort((a, b) => b.mtime - a.mtime);
}

export async function deleteProductDoc(cfg, name) {
  const safe = path.basename(name);
  if (!/\.products\.md$/i.test(safe)) throw new Error('无效的文档名');
  const file = findReport(cfg, safe, 'product-guess');
  if (!file) throw new Error('文档不存在');
  await fsp.unlink(file);
}

// Ranking table for one product doc, for the panel.
export async function loadProductRanking(cfg, name) {
  const safe = path.basename(name);
  if (!/\.products\.md$/i.test(safe)) throw new Error('无效的文档名');
  const file = findReport(cfg, safe, 'product-guess');
  if (!file) throw new Error('文档不存在');
  const text = await fsp.readFile(file, 'utf8');
  return parseProductRanking(text);
}
