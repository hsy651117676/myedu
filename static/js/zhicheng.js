/**
 * 职称字典（前端常量）
 * 由 职称字典.xlsx 生成：行业 → 级别 → 名称，三级级联，可模糊搜索
 * 结构与 main/utils/zhicheng.py 保持一致，两处同改
 */
window.ZHICHENG = {
  "levels": [
    "正高级",
    "副高级",
    "中级",
    "初级（助理级）",
    "员级"
  ],
  "options": [
    {
      "value": "中小学（幼儿园）教师",
      "label": "中小学（幼儿园）教师",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级教师",
              "label": "正高级教师"
            },
            {
              "value": "正高级教师（中学）",
              "label": "正高级教师（中学）"
            },
            {
              "value": "正高级教师（小学）",
              "label": "正高级教师（小学）"
            },
            {
              "value": "正高级教师（幼儿园）",
              "label": "正高级教师（幼儿园）"
            },
            {
              "value": "正高级教师（中）",
              "label": "正高级教师（中）"
            },
            {
              "value": "正高级教师（小）",
              "label": "正高级教师（小）"
            },
            {
              "value": "正高级教师（幼）",
              "label": "正高级教师（幼）"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级教师",
              "label": "高级教师"
            },
            {
              "value": "中学高级教师",
              "label": "中学高级教师"
            },
            {
              "value": "高级教师（中学）",
              "label": "高级教师（中学）"
            },
            {
              "value": "高级教师（小学）",
              "label": "高级教师（小学）"
            },
            {
              "value": "高级教师（幼儿园）",
              "label": "高级教师（幼儿园）"
            },
            {
              "value": "中小学高级教师",
              "label": "中小学高级教师"
            },
            {
              "value": "高级教师（中）",
              "label": "高级教师（中）"
            },
            {
              "value": "高级教师（小）",
              "label": "高级教师（小）"
            },
            {
              "value": "高级教师（幼）",
              "label": "高级教师（幼）"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "一级教师",
              "label": "一级教师"
            },
            {
              "value": "中学一级教师",
              "label": "中学一级教师"
            },
            {
              "value": "小学高级教师",
              "label": "小学高级教师"
            },
            {
              "value": "幼儿园高级教师",
              "label": "幼儿园高级教师"
            },
            {
              "value": "一级教师（中学）",
              "label": "一级教师（中学）"
            },
            {
              "value": "一级教师（小学）",
              "label": "一级教师（小学）"
            },
            {
              "value": "一级教师（幼儿园）",
              "label": "一级教师（幼儿园）"
            },
            {
              "value": "一级教师（中）",
              "label": "一级教师（中）"
            },
            {
              "value": "一级教师（小）",
              "label": "一级教师（小）"
            },
            {
              "value": "一级教师（幼）",
              "label": "一级教师（幼）"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二级教师",
              "label": "二级教师"
            },
            {
              "value": "中学二级教师",
              "label": "中学二级教师"
            },
            {
              "value": "小学一级教师",
              "label": "小学一级教师"
            },
            {
              "value": "幼儿园一级教师",
              "label": "幼儿园一级教师"
            },
            {
              "value": "二级教师（中学）",
              "label": "二级教师（中学）"
            },
            {
              "value": "二级教师（小学）",
              "label": "二级教师（小学）"
            },
            {
              "value": "二级教师（幼儿园）",
              "label": "二级教师（幼儿园）"
            },
            {
              "value": "二级教师（中）",
              "label": "二级教师（中）"
            },
            {
              "value": "二级教师（小）",
              "label": "二级教师（小）"
            },
            {
              "value": "二级教师（幼）",
              "label": "二级教师（幼）"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "三级教师",
              "label": "三级教师"
            },
            {
              "value": "中学三级教师",
              "label": "中学三级教师"
            },
            {
              "value": "小学二级教师",
              "label": "小学二级教师"
            },
            {
              "value": "小学三级教师",
              "label": "小学三级教师"
            },
            {
              "value": "幼儿园二级教师",
              "label": "幼儿园二级教师"
            },
            {
              "value": "幼儿园三级教师",
              "label": "幼儿园三级教师"
            },
            {
              "value": "三级教师（中学）",
              "label": "三级教师（中学）"
            },
            {
              "value": "三级教师（小学）",
              "label": "三级教师（小学）"
            },
            {
              "value": "三级教师（幼儿园）",
              "label": "三级教师（幼儿园）"
            },
            {
              "value": "三级教师（中）",
              "label": "三级教师（中）"
            },
            {
              "value": "三级教师（小）",
              "label": "三级教师（小）"
            },
            {
              "value": "三级教师（幼）",
              "label": "三级教师（幼）"
            }
          ]
        }
      ]
    },
    {
      "value": "中等职业学校教师（文化课、专业课）",
      "label": "中等职业学校教师（文化课、专业课）",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级讲师",
              "label": "正高级讲师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级讲师",
              "label": "高级讲师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "讲师",
              "label": "讲师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理讲师",
              "label": "助理讲师"
            }
          ]
        }
      ]
    },
    {
      "value": "中等职业学校教师（实习指导教师）",
      "label": "中等职业学校教师（实习指导教师）",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级实习指导教师",
              "label": "正高级实习指导教师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级实习指导教师",
              "label": "高级实习指导教师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "一级实习指导教师",
              "label": "一级实习指导教师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二级实习指导教师",
              "label": "二级实习指导教师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "三级实习指导教师",
              "label": "三级实习指导教师"
            }
          ]
        }
      ]
    },
    {
      "value": "技工院校教师（文化、技术理论课）",
      "label": "技工院校教师（文化、技术理论课）",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级讲师",
              "label": "正高级讲师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级讲师",
              "label": "高级讲师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "讲师",
              "label": "讲师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理讲师",
              "label": "助理讲师"
            }
          ]
        }
      ]
    },
    {
      "value": "技工院校教师（生产实习课指导）",
      "label": "技工院校教师（生产实习课指导）",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级实习指导教师",
              "label": "正高级实习指导教师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级实习指导教师",
              "label": "高级实习指导教师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "一级实习指导教师",
              "label": "一级实习指导教师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二级实习指导教师",
              "label": "二级实习指导教师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "三级实习指导教师",
              "label": "三级实习指导教师"
            }
          ]
        }
      ]
    },
    {
      "value": "高等学校教师",
      "label": "高等学校教师",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "教授",
              "label": "教授"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副教授",
              "label": "副教授"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "讲师",
              "label": "讲师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助教",
              "label": "助教"
            }
          ]
        }
      ]
    },
    {
      "value": "自然科学研究人员",
      "label": "自然科学研究人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "研究员",
              "label": "研究员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副研究员",
              "label": "副研究员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "助理研究员",
              "label": "助理研究员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "研究实习员",
              "label": "研究实习员"
            }
          ]
        }
      ]
    },
    {
      "value": "社会科学研究人员",
      "label": "社会科学研究人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "研究员",
              "label": "研究员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副研究员",
              "label": "副研究员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "助理研究员",
              "label": "助理研究员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "研究实习员",
              "label": "研究实习员"
            }
          ]
        }
      ]
    },
    {
      "value": "工程技术人员",
      "label": "工程技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级工程师",
              "label": "正高级工程师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级工程师",
              "label": "高级工程师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "工程师",
              "label": "工程师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理工程师",
              "label": "助理工程师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "技术员",
              "label": "技术员"
            }
          ]
        }
      ]
    },
    {
      "value": "实验技术人员",
      "label": "实验技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级实验师",
              "label": "正高级实验师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级实验师",
              "label": "高级实验师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "实验师",
              "label": "实验师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理实验师",
              "label": "助理实验师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "实验员",
              "label": "实验员"
            }
          ]
        }
      ]
    },
    {
      "value": "农业技术人员",
      "label": "农业技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级农艺师",
              "label": "正高级农艺师"
            },
            {
              "value": "正高级兽医师",
              "label": "正高级兽医师"
            },
            {
              "value": "正高级畜牧师",
              "label": "正高级畜牧师"
            },
            {
              "value": "农业技术推广研究员",
              "label": "农业技术推广研究员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级农艺师",
              "label": "高级农艺师"
            },
            {
              "value": "高级兽医师",
              "label": "高级兽医师"
            },
            {
              "value": "高级畜牧师",
              "label": "高级畜牧师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "农艺师",
              "label": "农艺师"
            },
            {
              "value": "兽医师",
              "label": "兽医师"
            },
            {
              "value": "畜牧师",
              "label": "畜牧师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理农艺师",
              "label": "助理农艺师"
            },
            {
              "value": "助理兽医师",
              "label": "助理兽医师"
            },
            {
              "value": "助理畜牧师",
              "label": "助理畜牧师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "农业技术员",
              "label": "农业技术员"
            },
            {
              "value": "兽医技术员",
              "label": "兽医技术员"
            },
            {
              "value": "畜牧技术员",
              "label": "畜牧技术员"
            }
          ]
        }
      ]
    },
    {
      "value": "卫生技术人员",
      "label": "卫生技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "主任医师",
              "label": "主任医师"
            },
            {
              "value": "主任药师",
              "label": "主任药师"
            },
            {
              "value": "主任护师",
              "label": "主任护师"
            },
            {
              "value": "主任技师",
              "label": "主任技师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副主任医师",
              "label": "副主任医师"
            },
            {
              "value": "副主任药师",
              "label": "副主任药师"
            },
            {
              "value": "副主任护师",
              "label": "副主任护师"
            },
            {
              "value": "副主任技师",
              "label": "副主任技师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "主治医师",
              "label": "主治医师"
            },
            {
              "value": "主管药师",
              "label": "主管药师"
            },
            {
              "value": "主管护师",
              "label": "主管护师"
            },
            {
              "value": "主管技师",
              "label": "主管技师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "医师",
              "label": "医师"
            },
            {
              "value": "药师",
              "label": "药师"
            },
            {
              "value": "护师",
              "label": "护师"
            },
            {
              "value": "技师",
              "label": "技师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "医士",
              "label": "医士"
            },
            {
              "value": "药士",
              "label": "药士"
            },
            {
              "value": "护士",
              "label": "护士"
            },
            {
              "value": "技士",
              "label": "技士"
            }
          ]
        }
      ]
    },
    {
      "value": "经济专业人员",
      "label": "经济专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级经济师",
              "label": "正高级经济师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级经济师",
              "label": "高级经济师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "经济师",
              "label": "经济师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理经济师",
              "label": "助理经济师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "经济员",
              "label": "经济员"
            }
          ]
        }
      ]
    },
    {
      "value": "会计专业人员",
      "label": "会计专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级会计师",
              "label": "正高级会计师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级会计师",
              "label": "高级会计师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "会计师",
              "label": "会计师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理会计师",
              "label": "助理会计师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "会计员",
              "label": "会计员"
            }
          ]
        }
      ]
    },
    {
      "value": "审计专业人员",
      "label": "审计专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级审计师",
              "label": "正高级审计师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级审计师",
              "label": "高级审计师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "审计师",
              "label": "审计师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理审计师",
              "label": "助理审计师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "审计员",
              "label": "审计员"
            }
          ]
        }
      ]
    },
    {
      "value": "统计专业人员",
      "label": "统计专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级统计师",
              "label": "正高级统计师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级统计师",
              "label": "高级统计师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "统计师",
              "label": "统计师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理统计师",
              "label": "助理统计师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "统计员",
              "label": "统计员"
            }
          ]
        }
      ]
    },
    {
      "value": "新闻专业人员",
      "label": "新闻专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "高级记者",
              "label": "高级记者"
            },
            {
              "value": "高级编辑",
              "label": "高级编辑"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "主任记者",
              "label": "主任记者"
            },
            {
              "value": "主任编辑",
              "label": "主任编辑"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "记者",
              "label": "记者"
            },
            {
              "value": "编辑",
              "label": "编辑"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理记者",
              "label": "助理记者"
            },
            {
              "value": "助理编辑",
              "label": "助理编辑"
            }
          ]
        }
      ]
    },
    {
      "value": "出版专业人员",
      "label": "出版专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "编审",
              "label": "编审"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副编审",
              "label": "副编审"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "编辑",
              "label": "编辑"
            },
            {
              "value": "技术编辑",
              "label": "技术编辑"
            },
            {
              "value": "一级校对",
              "label": "一级校对"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理编辑",
              "label": "助理编辑"
            },
            {
              "value": "助理技术编辑",
              "label": "助理技术编辑"
            },
            {
              "value": "二级校对",
              "label": "二级校对"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "技术设计员",
              "label": "技术设计员"
            },
            {
              "value": "三级校对",
              "label": "三级校对"
            }
          ]
        }
      ]
    },
    {
      "value": "图书资料专业人员",
      "label": "图书资料专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "研究馆员",
              "label": "研究馆员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副研究馆员",
              "label": "副研究馆员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "馆员",
              "label": "馆员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理馆员",
              "label": "助理馆员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "管理员",
              "label": "管理员"
            }
          ]
        }
      ]
    },
    {
      "value": "文物博物专业人员",
      "label": "文物博物专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "研究馆员",
              "label": "研究馆员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副研究馆员",
              "label": "副研究馆员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "馆员",
              "label": "馆员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理馆员",
              "label": "助理馆员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "管理员",
              "label": "管理员"
            }
          ]
        }
      ]
    },
    {
      "value": "档案专业人员",
      "label": "档案专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "研究馆员",
              "label": "研究馆员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副研究馆员",
              "label": "副研究馆员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "馆员",
              "label": "馆员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理馆员",
              "label": "助理馆员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "管理员",
              "label": "管理员"
            }
          ]
        }
      ]
    },
    {
      "value": "广播电视播音人员",
      "label": "广播电视播音人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "播音指导",
              "label": "播音指导"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "主任播音员",
              "label": "主任播音员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "一级播音员",
              "label": "一级播音员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二级播音员",
              "label": "二级播音员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "三级播音员",
              "label": "三级播音员"
            }
          ]
        }
      ]
    },
    {
      "value": "翻译人员",
      "label": "翻译人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "译审",
              "label": "译审"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "副译审",
              "label": "副译审"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "翻译",
              "label": "翻译"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理翻译",
              "label": "助理翻译"
            }
          ]
        }
      ]
    },
    {
      "value": "律师",
      "label": "律师",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "一级律师",
              "label": "一级律师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "二级律师",
              "label": "二级律师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "三级律师",
              "label": "三级律师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "四级律师",
              "label": "四级律师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "律师助理",
              "label": "律师助理"
            }
          ]
        }
      ]
    },
    {
      "value": "公证员",
      "label": "公证员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "一级公证员",
              "label": "一级公证员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "二级公证员",
              "label": "二级公证员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "三级公证员",
              "label": "三级公证员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "四级公证员",
              "label": "四级公证员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "公证员助理",
              "label": "公证员助理"
            }
          ]
        }
      ]
    },
    {
      "value": "海关人员",
      "label": "海关人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "高级关务监督",
              "label": "高级关务监督"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "关务监督",
              "label": "关务监督"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理关务监督",
              "label": "助理关务监督"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "关务员",
              "label": "关务员"
            }
          ]
        }
      ]
    },
    {
      "value": "船舶技术人员",
      "label": "船舶技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级船长",
              "label": "正高级船长"
            },
            {
              "value": "正高级轮机长",
              "label": "正高级轮机长"
            },
            {
              "value": "正高级船舶电子员",
              "label": "正高级船舶电子员"
            },
            {
              "value": "正高级引航员",
              "label": "正高级引航员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级船长",
              "label": "高级船长"
            },
            {
              "value": "高级轮机长",
              "label": "高级轮机长"
            },
            {
              "value": "高级船舶电子员",
              "label": "高级船舶电子员"
            },
            {
              "value": "高级报务员",
              "label": "高级报务员"
            },
            {
              "value": "高级引航员",
              "label": "高级引航员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "船长、大副",
              "label": "船长、大副"
            },
            {
              "value": "轮机长、大管轮",
              "label": "轮机长、大管轮"
            },
            {
              "value": "通用电机员、一等电机员",
              "label": "通用电机员、一等电机员"
            },
            {
              "value": "通用报务员、一等报务员",
              "label": "通用报务员、一等报务员"
            },
            {
              "value": "一等引航员、二等引航员",
              "label": "一等引航员、二等引航员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二副、三副",
              "label": "二副、三副"
            },
            {
              "value": "二管轮、三管轮",
              "label": "二管轮、三管轮"
            },
            {
              "value": "二等电机员",
              "label": "二等电机员"
            },
            {
              "value": "二等报务员、限用报务员",
              "label": "二等报务员、限用报务员"
            },
            {
              "value": "三等引航员、助理引航员",
              "label": "三等引航员、助理引航员"
            }
          ]
        }
      ]
    },
    {
      "value": "民用航空飞行技术人员",
      "label": "民用航空飞行技术人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级飞行员",
              "label": "正高级飞行员"
            },
            {
              "value": "正高级领航员",
              "label": "正高级领航员"
            },
            {
              "value": "正高级飞行通信员",
              "label": "正高级飞行通信员"
            },
            {
              "value": "正高级飞行机械员",
              "label": "正高级飞行机械员"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "一级飞行员",
              "label": "一级飞行员"
            },
            {
              "value": "一级领航员",
              "label": "一级领航员"
            },
            {
              "value": "一级飞行通信员",
              "label": "一级飞行通信员"
            },
            {
              "value": "一级飞行机械员",
              "label": "一级飞行机械员"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "二级飞行员",
              "label": "二级飞行员"
            },
            {
              "value": "二级领航员",
              "label": "二级领航员"
            },
            {
              "value": "二级飞行通信员",
              "label": "二级飞行通信员"
            },
            {
              "value": "二级飞行机械员",
              "label": "二级飞行机械员"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "三级飞行员",
              "label": "三级飞行员"
            },
            {
              "value": "三级领航员",
              "label": "三级领航员"
            },
            {
              "value": "三级飞行通信员",
              "label": "三级飞行通信员"
            },
            {
              "value": "三级飞行机械员",
              "label": "三级飞行机械员"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "四级飞行员",
              "label": "四级飞行员"
            },
            {
              "value": "四级领航员",
              "label": "四级领航员"
            },
            {
              "value": "四级飞行通信员",
              "label": "四级飞行通信员"
            },
            {
              "value": "四级飞行机械员",
              "label": "四级飞行机械员"
            }
          ]
        }
      ]
    },
    {
      "value": "艺术专业人员",
      "label": "艺术专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "一级编剧",
              "label": "一级编剧"
            },
            {
              "value": "一级文学创作",
              "label": "一级文学创作"
            },
            {
              "value": "一级作曲",
              "label": "一级作曲"
            },
            {
              "value": "一级导演",
              "label": "一级导演"
            },
            {
              "value": "一级演员",
              "label": "一级演员"
            },
            {
              "value": "一级演奏员",
              "label": "一级演奏员"
            },
            {
              "value": "一级指挥",
              "label": "一级指挥"
            },
            {
              "value": "一级美术师",
              "label": "一级美术师"
            },
            {
              "value": "一级舞美设计师",
              "label": "一级舞美设计师"
            },
            {
              "value": "高级舞台技师",
              "label": "高级舞台技师"
            },
            {
              "value": "电影放映主任技师",
              "label": "电影放映主任技师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "二级编剧",
              "label": "二级编剧"
            },
            {
              "value": "二级文学创作",
              "label": "二级文学创作"
            },
            {
              "value": "二级作曲",
              "label": "二级作曲"
            },
            {
              "value": "二级导演",
              "label": "二级导演"
            },
            {
              "value": "二级演员",
              "label": "二级演员"
            },
            {
              "value": "二级演奏员",
              "label": "二级演奏员"
            },
            {
              "value": "二级指挥",
              "label": "二级指挥"
            },
            {
              "value": "二级美术师",
              "label": "二级美术师"
            },
            {
              "value": "二级舞美设计师",
              "label": "二级舞美设计师"
            },
            {
              "value": "主任舞台技师",
              "label": "主任舞台技师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "三级编剧",
              "label": "三级编剧"
            },
            {
              "value": "三级文学创作",
              "label": "三级文学创作"
            },
            {
              "value": "三级作曲",
              "label": "三级作曲"
            },
            {
              "value": "三级导演",
              "label": "三级导演"
            },
            {
              "value": "三级演员",
              "label": "三级演员"
            },
            {
              "value": "三级演奏员",
              "label": "三级演奏员"
            },
            {
              "value": "三级指挥",
              "label": "三级指挥"
            },
            {
              "value": "三级美术师",
              "label": "三级美术师"
            },
            {
              "value": "三级舞美设计师",
              "label": "三级舞美设计师"
            },
            {
              "value": "舞台技师",
              "label": "舞台技师"
            },
            {
              "value": "电影放映技师",
              "label": "电影放映技师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "四级编剧",
              "label": "四级编剧"
            },
            {
              "value": "四级文学创作",
              "label": "四级文学创作"
            },
            {
              "value": "四级作曲",
              "label": "四级作曲"
            },
            {
              "value": "四级导演",
              "label": "四级导演"
            },
            {
              "value": "四级演员",
              "label": "四级演员"
            },
            {
              "value": "四级演奏员",
              "label": "四级演奏员"
            },
            {
              "value": "四级指挥",
              "label": "四级指挥"
            },
            {
              "value": "四级美术师",
              "label": "四级美术师"
            },
            {
              "value": "四级舞美设计师",
              "label": "四级舞美设计师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "舞台技术员",
              "label": "舞台技术员"
            },
            {
              "value": "电影放映技术员",
              "label": "电影放映技术员"
            }
          ]
        }
      ]
    },
    {
      "value": "工艺美术专业人员",
      "label": "工艺美术专业人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "正高级工艺美术师",
              "label": "正高级工艺美术师"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级工艺美术师",
              "label": "高级工艺美术师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "工艺美术师",
              "label": "工艺美术师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理工艺美术师",
              "label": "助理工艺美术师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "工艺美术员",
              "label": "工艺美术员"
            }
          ]
        }
      ]
    },
    {
      "value": "体育教练员",
      "label": "体育教练员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "国家级教练",
              "label": "国家级教练"
            }
          ]
        },
        {
          "value": "副高级",
          "label": "副高级",
          "children": [
            {
              "value": "高级教练",
              "label": "高级教练"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "一级教练",
              "label": "一级教练"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "二级教练",
              "label": "二级教练"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "三级教练",
              "label": "三级教练"
            }
          ]
        }
      ]
    },
    {
      "value": "思想政治工作人员",
      "label": "思想政治工作人员",
      "children": [
        {
          "value": "正高级",
          "label": "正高级",
          "children": [
            {
              "value": "高级政工师",
              "label": "高级政工师"
            }
          ]
        },
        {
          "value": "中级",
          "label": "中级",
          "children": [
            {
              "value": "政工师",
              "label": "政工师"
            }
          ]
        },
        {
          "value": "初级（助理级）",
          "label": "初级（助理级）",
          "children": [
            {
              "value": "助理政工师",
              "label": "助理政工师"
            }
          ]
        },
        {
          "value": "员级",
          "label": "员级",
          "children": [
            {
              "value": "政工员",
              "label": "政工员"
            }
          ]
        }
      ]
    },
    {
      "value": "管理岗位",
      "label": "管理岗位",
      "children": [
        {
          "value": "管理岗等级",
          "label": "管理岗等级",
          "children": [
            {
              "value": "管理岗一级（部级正职）",
              "label": "管理岗一级（部级正职）"
            },
            {
              "value": "管理岗二级（部级副职）",
              "label": "管理岗二级（部级副职）"
            },
            {
              "value": "管理岗三级（厅级正职）",
              "label": "管理岗三级（厅级正职）"
            },
            {
              "value": "管理岗四级（厅级副职）",
              "label": "管理岗四级（厅级副职）"
            },
            {
              "value": "管理岗五级（处级正职）",
              "label": "管理岗五级（处级正职）"
            },
            {
              "value": "管理岗六级（处级副职）",
              "label": "管理岗六级（处级副职）"
            },
            {
              "value": "管理岗七级（科级正职）",
              "label": "管理岗七级（科级正职）"
            },
            {
              "value": "管理岗八级（科级副职）",
              "label": "管理岗八级（科级副职）"
            },
            {
              "value": "管理岗九级（科员）",
              "label": "管理岗九级（科员）"
            },
            {
              "value": "管理岗十级（办事员）",
              "label": "管理岗十级（办事员）"
            }
          ]
        }
      ]
    },
    {
      "value": "公务员",
      "label": "公务员",
      "children": [
        {
          "value": "综合管理类",
          "label": "综合管理类",
          "children": [
            {
              "value": "一级巡视员",
              "label": "一级巡视员"
            },
            {
              "value": "二级巡视员",
              "label": "二级巡视员"
            },
            {
              "value": "一级调研员",
              "label": "一级调研员"
            },
            {
              "value": "二级调研员",
              "label": "二级调研员"
            },
            {
              "value": "三级调研员",
              "label": "三级调研员"
            },
            {
              "value": "四级调研员",
              "label": "四级调研员"
            },
            {
              "value": "一级主任科员",
              "label": "一级主任科员"
            },
            {
              "value": "二级主任科员",
              "label": "二级主任科员"
            },
            {
              "value": "三级主任科员",
              "label": "三级主任科员"
            },
            {
              "value": "四级主任科员",
              "label": "四级主任科员"
            },
            {
              "value": "一级科员",
              "label": "一级科员"
            },
            {
              "value": "二级科员",
              "label": "二级科员"
            }
          ]
        },
        {
          "value": "行政执法类",
          "label": "行政执法类",
          "children": [
            {
              "value": "督办",
              "label": "督办"
            },
            {
              "value": "一级高级主办",
              "label": "一级高级主办"
            },
            {
              "value": "二级高级主办",
              "label": "二级高级主办"
            },
            {
              "value": "三级高级主办",
              "label": "三级高级主办"
            },
            {
              "value": "四级高级主办",
              "label": "四级高级主办"
            },
            {
              "value": "一级主办",
              "label": "一级主办"
            },
            {
              "value": "二级主办",
              "label": "二级主办"
            },
            {
              "value": "三级主办",
              "label": "三级主办"
            },
            {
              "value": "四级主办",
              "label": "四级主办"
            },
            {
              "value": "一级行政执法员",
              "label": "一级行政执法员"
            },
            {
              "value": "二级行政执法员",
              "label": "二级行政执法员"
            }
          ]
        },
        {
          "value": "专业技术类",
          "label": "专业技术类",
          "children": [
            {
              "value": "一级总监",
              "label": "一级总监"
            },
            {
              "value": "二级总监",
              "label": "二级总监"
            },
            {
              "value": "一级高级主管",
              "label": "一级高级主管"
            },
            {
              "value": "二级高级主管",
              "label": "二级高级主管"
            },
            {
              "value": "三级高级主管",
              "label": "三级高级主管"
            },
            {
              "value": "四级高级主管",
              "label": "四级高级主管"
            },
            {
              "value": "一级主管",
              "label": "一级主管"
            },
            {
              "value": "二级主管",
              "label": "二级主管"
            },
            {
              "value": "三级主管",
              "label": "三级主管"
            },
            {
              "value": "四级主管",
              "label": "四级主管"
            },
            {
              "value": "专业技术员",
              "label": "专业技术员"
            }
          ]
        }
      ]
    },
    {
      "value": "工勤技能岗位",
      "label": "工勤技能岗位",
      "children": [
        {
          "value": "技术等级",
          "label": "技术等级",
          "children": [
            {
              "value": "技术工一级（高级技师）",
              "label": "技术工一级（高级技师）"
            },
            {
              "value": "技术工二级（技师）",
              "label": "技术工二级（技师）"
            },
            {
              "value": "技术工三级（高级工）",
              "label": "技术工三级（高级工）"
            },
            {
              "value": "技术工四级（中级工）",
              "label": "技术工四级（中级工）"
            },
            {
              "value": "技术工五级（初级工）",
              "label": "技术工五级（初级工）"
            },
            {
              "value": "普通工",
              "label": "普通工"
            }
          ]
        }
      ]
    }
  ],
  "nameToLevel": {
    "正高级教师": "正高级",
    "高级教师": "副高级",
    "一级教师": "中级",
    "二级教师": "初级（助理级）",
    "三级教师": "员级",
    "正高级讲师": "正高级",
    "高级讲师": "副高级",
    "讲师": "中级",
    "助理讲师": "初级（助理级）",
    "正高级实习指导教师": "正高级",
    "高级实习指导教师": "副高级",
    "一级实习指导教师": "中级",
    "二级实习指导教师": "初级（助理级）",
    "三级实习指导教师": "员级",
    "教授": "正高级",
    "副教授": "副高级",
    "助教": "初级（助理级）",
    "研究员": "正高级",
    "副研究员": "副高级",
    "助理研究员": "中级",
    "研究实习员": "初级（助理级）",
    "正高级工程师": "正高级",
    "高级工程师": "副高级",
    "工程师": "中级",
    "助理工程师": "初级（助理级）",
    "技术员": "员级",
    "正高级实验师": "正高级",
    "高级实验师": "副高级",
    "实验师": "中级",
    "助理实验师": "初级（助理级）",
    "实验员": "员级",
    "正高级农艺师": "正高级",
    "正高级兽医师": "正高级",
    "正高级畜牧师": "正高级",
    "农业技术推广研究员": "正高级",
    "高级农艺师": "副高级",
    "高级兽医师": "副高级",
    "高级畜牧师": "副高级",
    "农艺师": "中级",
    "兽医师": "中级",
    "畜牧师": "中级",
    "助理农艺师": "初级（助理级）",
    "助理兽医师": "初级（助理级）",
    "助理畜牧师": "初级（助理级）",
    "农业技术员": "员级",
    "兽医技术员": "员级",
    "畜牧技术员": "员级",
    "主任医师": "正高级",
    "主任药师": "正高级",
    "主任护师": "正高级",
    "主任技师": "正高级",
    "副主任医师": "副高级",
    "副主任药师": "副高级",
    "副主任护师": "副高级",
    "副主任技师": "副高级",
    "主治医师": "中级",
    "主管药师": "中级",
    "主管护师": "中级",
    "主管技师": "中级",
    "医师": "初级（助理级）",
    "药师": "初级（助理级）",
    "护师": "初级（助理级）",
    "技师": "初级（助理级）",
    "医士": "员级",
    "药士": "员级",
    "护士": "员级",
    "技士": "员级",
    "正高级经济师": "正高级",
    "高级经济师": "副高级",
    "经济师": "中级",
    "助理经济师": "初级（助理级）",
    "经济员": "员级",
    "正高级会计师": "正高级",
    "高级会计师": "副高级",
    "会计师": "中级",
    "助理会计师": "初级（助理级）",
    "会计员": "员级",
    "正高级审计师": "正高级",
    "高级审计师": "副高级",
    "审计师": "中级",
    "助理审计师": "初级（助理级）",
    "审计员": "员级",
    "正高级统计师": "正高级",
    "高级统计师": "副高级",
    "统计师": "中级",
    "助理统计师": "初级（助理级）",
    "统计员": "员级",
    "高级记者": "正高级",
    "高级编辑": "正高级",
    "主任记者": "副高级",
    "主任编辑": "副高级",
    "记者": "中级",
    "编辑": "中级",
    "助理记者": "初级（助理级）",
    "助理编辑": "初级（助理级）",
    "编审": "正高级",
    "副编审": "副高级",
    "技术编辑": "中级",
    "一级校对": "中级",
    "助理技术编辑": "初级（助理级）",
    "二级校对": "初级（助理级）",
    "技术设计员": "员级",
    "三级校对": "员级",
    "研究馆员": "正高级",
    "副研究馆员": "副高级",
    "馆员": "中级",
    "助理馆员": "初级（助理级）",
    "管理员": "员级",
    "播音指导": "正高级",
    "主任播音员": "副高级",
    "一级播音员": "中级",
    "二级播音员": "初级（助理级）",
    "三级播音员": "员级",
    "译审": "正高级",
    "副译审": "副高级",
    "翻译": "中级",
    "助理翻译": "初级（助理级）",
    "一级律师": "正高级",
    "二级律师": "副高级",
    "三级律师": "中级",
    "四级律师": "初级（助理级）",
    "律师助理": "员级",
    "一级公证员": "正高级",
    "二级公证员": "副高级",
    "三级公证员": "中级",
    "四级公证员": "初级（助理级）",
    "公证员助理": "员级",
    "高级关务监督": "正高级",
    "关务监督": "中级",
    "助理关务监督": "初级（助理级）",
    "关务员": "员级",
    "正高级船长": "正高级",
    "正高级轮机长": "正高级",
    "正高级船舶电子员": "正高级",
    "正高级引航员": "正高级",
    "高级船长": "副高级",
    "高级轮机长": "副高级",
    "高级船舶电子员": "副高级",
    "高级报务员": "副高级",
    "高级引航员": "副高级",
    "船长、大副": "中级",
    "轮机长、大管轮": "中级",
    "通用电机员、一等电机员": "中级",
    "通用报务员、一等报务员": "中级",
    "一等引航员、二等引航员": "中级",
    "二副、三副": "初级（助理级）",
    "二管轮、三管轮": "初级（助理级）",
    "二等电机员": "初级（助理级）",
    "二等报务员、限用报务员": "初级（助理级）",
    "三等引航员、助理引航员": "初级（助理级）",
    "正高级飞行员": "正高级",
    "正高级领航员": "正高级",
    "正高级飞行通信员": "正高级",
    "正高级飞行机械员": "正高级",
    "一级飞行员": "副高级",
    "一级领航员": "副高级",
    "一级飞行通信员": "副高级",
    "一级飞行机械员": "副高级",
    "二级飞行员": "中级",
    "二级领航员": "中级",
    "二级飞行通信员": "中级",
    "二级飞行机械员": "中级",
    "三级飞行员": "初级（助理级）",
    "三级领航员": "初级（助理级）",
    "三级飞行通信员": "初级（助理级）",
    "三级飞行机械员": "初级（助理级）",
    "四级飞行员": "员级",
    "四级领航员": "员级",
    "四级飞行通信员": "员级",
    "四级飞行机械员": "员级",
    "一级编剧": "正高级",
    "一级文学创作": "正高级",
    "一级作曲": "正高级",
    "一级导演": "正高级",
    "一级演员": "正高级",
    "一级演奏员": "正高级",
    "一级指挥": "正高级",
    "一级美术师": "正高级",
    "一级舞美设计师": "正高级",
    "高级舞台技师": "正高级",
    "电影放映主任技师": "正高级",
    "二级编剧": "副高级",
    "二级文学创作": "副高级",
    "二级作曲": "副高级",
    "二级导演": "副高级",
    "二级演员": "副高级",
    "二级演奏员": "副高级",
    "二级指挥": "副高级",
    "二级美术师": "副高级",
    "二级舞美设计师": "副高级",
    "主任舞台技师": "副高级",
    "三级编剧": "中级",
    "三级文学创作": "中级",
    "三级作曲": "中级",
    "三级导演": "中级",
    "三级演员": "中级",
    "三级演奏员": "中级",
    "三级指挥": "中级",
    "三级美术师": "中级",
    "三级舞美设计师": "中级",
    "舞台技师": "中级",
    "电影放映技师": "中级",
    "四级编剧": "初级（助理级）",
    "四级文学创作": "初级（助理级）",
    "四级作曲": "初级（助理级）",
    "四级导演": "初级（助理级）",
    "四级演员": "初级（助理级）",
    "四级演奏员": "初级（助理级）",
    "四级指挥": "初级（助理级）",
    "四级美术师": "初级（助理级）",
    "四级舞美设计师": "初级（助理级）",
    "舞台技术员": "员级",
    "电影放映技术员": "员级",
    "正高级工艺美术师": "正高级",
    "高级工艺美术师": "副高级",
    "工艺美术师": "中级",
    "助理工艺美术师": "初级（助理级）",
    "工艺美术员": "员级",
    "国家级教练": "正高级",
    "高级教练": "副高级",
    "一级教练": "中级",
    "二级教练": "初级（助理级）",
    "三级教练": "员级",
    "高级政工师": "正高级",
    "政工师": "中级",
    "助理政工师": "初级（助理级）",
    "政工员": "员级"
  },
  "nameToSeries": {
    "正高级教师": "中小学（幼儿园）教师",
    "高级教师": "中小学（幼儿园）教师",
    "一级教师": "中小学（幼儿园）教师",
    "二级教师": "中小学（幼儿园）教师",
    "三级教师": "中小学（幼儿园）教师",
    "正高级讲师": "技工院校教师（文化、技术理论课）",
    "高级讲师": "技工院校教师（文化、技术理论课）",
    "讲师": "高等学校教师",
    "助理讲师": "技工院校教师（文化、技术理论课）",
    "正高级实习指导教师": "技工院校教师（生产实习课指导）",
    "高级实习指导教师": "技工院校教师（生产实习课指导）",
    "一级实习指导教师": "技工院校教师（生产实习课指导）",
    "二级实习指导教师": "技工院校教师（生产实习课指导）",
    "三级实习指导教师": "技工院校教师（生产实习课指导）",
    "教授": "高等学校教师",
    "副教授": "高等学校教师",
    "助教": "高等学校教师",
    "研究员": "社会科学研究人员",
    "副研究员": "社会科学研究人员",
    "助理研究员": "社会科学研究人员",
    "研究实习员": "社会科学研究人员",
    "正高级工程师": "工程技术人员",
    "高级工程师": "工程技术人员",
    "工程师": "工程技术人员",
    "助理工程师": "工程技术人员",
    "技术员": "工程技术人员",
    "正高级实验师": "实验技术人员",
    "高级实验师": "实验技术人员",
    "实验师": "实验技术人员",
    "助理实验师": "实验技术人员",
    "实验员": "实验技术人员",
    "正高级农艺师": "农业技术人员",
    "正高级兽医师": "农业技术人员",
    "正高级畜牧师": "农业技术人员",
    "农业技术推广研究员": "农业技术人员",
    "高级农艺师": "农业技术人员",
    "高级兽医师": "农业技术人员",
    "高级畜牧师": "农业技术人员",
    "农艺师": "农业技术人员",
    "兽医师": "农业技术人员",
    "畜牧师": "农业技术人员",
    "助理农艺师": "农业技术人员",
    "助理兽医师": "农业技术人员",
    "助理畜牧师": "农业技术人员",
    "农业技术员": "农业技术人员",
    "兽医技术员": "农业技术人员",
    "畜牧技术员": "农业技术人员",
    "主任医师": "卫生技术人员",
    "主任药师": "卫生技术人员",
    "主任护师": "卫生技术人员",
    "主任技师": "卫生技术人员",
    "副主任医师": "卫生技术人员",
    "副主任药师": "卫生技术人员",
    "副主任护师": "卫生技术人员",
    "副主任技师": "卫生技术人员",
    "主治医师": "卫生技术人员",
    "主管药师": "卫生技术人员",
    "主管护师": "卫生技术人员",
    "主管技师": "卫生技术人员",
    "医师": "卫生技术人员",
    "药师": "卫生技术人员",
    "护师": "卫生技术人员",
    "技师": "卫生技术人员",
    "医士": "卫生技术人员",
    "药士": "卫生技术人员",
    "护士": "卫生技术人员",
    "技士": "卫生技术人员",
    "正高级经济师": "经济专业人员",
    "高级经济师": "经济专业人员",
    "经济师": "经济专业人员",
    "助理经济师": "经济专业人员",
    "经济员": "经济专业人员",
    "正高级会计师": "会计专业人员",
    "高级会计师": "会计专业人员",
    "会计师": "会计专业人员",
    "助理会计师": "会计专业人员",
    "会计员": "会计专业人员",
    "正高级审计师": "审计专业人员",
    "高级审计师": "审计专业人员",
    "审计师": "审计专业人员",
    "助理审计师": "审计专业人员",
    "审计员": "审计专业人员",
    "正高级统计师": "统计专业人员",
    "高级统计师": "统计专业人员",
    "统计师": "统计专业人员",
    "助理统计师": "统计专业人员",
    "统计员": "统计专业人员",
    "高级记者": "新闻专业人员",
    "高级编辑": "新闻专业人员",
    "主任记者": "新闻专业人员",
    "主任编辑": "新闻专业人员",
    "记者": "新闻专业人员",
    "编辑": "出版专业人员",
    "助理记者": "新闻专业人员",
    "助理编辑": "出版专业人员",
    "编审": "出版专业人员",
    "副编审": "出版专业人员",
    "技术编辑": "出版专业人员",
    "一级校对": "出版专业人员",
    "助理技术编辑": "出版专业人员",
    "二级校对": "出版专业人员",
    "技术设计员": "出版专业人员",
    "三级校对": "出版专业人员",
    "研究馆员": "档案专业人员",
    "副研究馆员": "档案专业人员",
    "馆员": "档案专业人员",
    "助理馆员": "档案专业人员",
    "管理员": "档案专业人员",
    "播音指导": "广播电视播音人员",
    "主任播音员": "广播电视播音人员",
    "一级播音员": "广播电视播音人员",
    "二级播音员": "广播电视播音人员",
    "三级播音员": "广播电视播音人员",
    "译审": "翻译人员",
    "副译审": "翻译人员",
    "翻译": "翻译人员",
    "助理翻译": "翻译人员",
    "一级律师": "律师",
    "二级律师": "律师",
    "三级律师": "律师",
    "四级律师": "律师",
    "律师助理": "律师",
    "一级公证员": "公证员",
    "二级公证员": "公证员",
    "三级公证员": "公证员",
    "四级公证员": "公证员",
    "公证员助理": "公证员",
    "高级关务监督": "海关人员",
    "关务监督": "海关人员",
    "助理关务监督": "海关人员",
    "关务员": "海关人员",
    "正高级船长": "船舶技术人员",
    "正高级轮机长": "船舶技术人员",
    "正高级船舶电子员": "船舶技术人员",
    "正高级引航员": "船舶技术人员",
    "高级船长": "船舶技术人员",
    "高级轮机长": "船舶技术人员",
    "高级船舶电子员": "船舶技术人员",
    "高级报务员": "船舶技术人员",
    "高级引航员": "船舶技术人员",
    "船长、大副": "船舶技术人员",
    "轮机长、大管轮": "船舶技术人员",
    "通用电机员、一等电机员": "船舶技术人员",
    "通用报务员、一等报务员": "船舶技术人员",
    "一等引航员、二等引航员": "船舶技术人员",
    "二副、三副": "船舶技术人员",
    "二管轮、三管轮": "船舶技术人员",
    "二等电机员": "船舶技术人员",
    "二等报务员、限用报务员": "船舶技术人员",
    "三等引航员、助理引航员": "船舶技术人员",
    "正高级飞行员": "民用航空飞行技术人员",
    "正高级领航员": "民用航空飞行技术人员",
    "正高级飞行通信员": "民用航空飞行技术人员",
    "正高级飞行机械员": "民用航空飞行技术人员",
    "一级飞行员": "民用航空飞行技术人员",
    "一级领航员": "民用航空飞行技术人员",
    "一级飞行通信员": "民用航空飞行技术人员",
    "一级飞行机械员": "民用航空飞行技术人员",
    "二级飞行员": "民用航空飞行技术人员",
    "二级领航员": "民用航空飞行技术人员",
    "二级飞行通信员": "民用航空飞行技术人员",
    "二级飞行机械员": "民用航空飞行技术人员",
    "三级飞行员": "民用航空飞行技术人员",
    "三级领航员": "民用航空飞行技术人员",
    "三级飞行通信员": "民用航空飞行技术人员",
    "三级飞行机械员": "民用航空飞行技术人员",
    "四级飞行员": "民用航空飞行技术人员",
    "四级领航员": "民用航空飞行技术人员",
    "四级飞行通信员": "民用航空飞行技术人员",
    "四级飞行机械员": "民用航空飞行技术人员",
    "一级编剧": "艺术专业人员",
    "一级文学创作": "艺术专业人员",
    "一级作曲": "艺术专业人员",
    "一级导演": "艺术专业人员",
    "一级演员": "艺术专业人员",
    "一级演奏员": "艺术专业人员",
    "一级指挥": "艺术专业人员",
    "一级美术师": "艺术专业人员",
    "一级舞美设计师": "艺术专业人员",
    "高级舞台技师": "艺术专业人员",
    "电影放映主任技师": "艺术专业人员",
    "二级编剧": "艺术专业人员",
    "二级文学创作": "艺术专业人员",
    "二级作曲": "艺术专业人员",
    "二级导演": "艺术专业人员",
    "二级演员": "艺术专业人员",
    "二级演奏员": "艺术专业人员",
    "二级指挥": "艺术专业人员",
    "二级美术师": "艺术专业人员",
    "二级舞美设计师": "艺术专业人员",
    "主任舞台技师": "艺术专业人员",
    "三级编剧": "艺术专业人员",
    "三级文学创作": "艺术专业人员",
    "三级作曲": "艺术专业人员",
    "三级导演": "艺术专业人员",
    "三级演员": "艺术专业人员",
    "三级演奏员": "艺术专业人员",
    "三级指挥": "艺术专业人员",
    "三级美术师": "艺术专业人员",
    "三级舞美设计师": "艺术专业人员",
    "舞台技师": "艺术专业人员",
    "电影放映技师": "艺术专业人员",
    "四级编剧": "艺术专业人员",
    "四级文学创作": "艺术专业人员",
    "四级作曲": "艺术专业人员",
    "四级导演": "艺术专业人员",
    "四级演员": "艺术专业人员",
    "四级演奏员": "艺术专业人员",
    "四级指挥": "艺术专业人员",
    "四级美术师": "艺术专业人员",
    "四级舞美设计师": "艺术专业人员",
    "舞台技术员": "艺术专业人员",
    "电影放映技术员": "艺术专业人员",
    "正高级工艺美术师": "工艺美术专业人员",
    "高级工艺美术师": "工艺美术专业人员",
    "工艺美术师": "工艺美术专业人员",
    "助理工艺美术师": "工艺美术专业人员",
    "工艺美术员": "工艺美术专业人员",
    "国家级教练": "体育教练员",
    "高级教练": "体育教练员",
    "一级教练": "体育教练员",
    "二级教练": "体育教练员",
    "三级教练": "体育教练员",
    "高级政工师": "思想政治工作人员",
    "政工师": "思想政治工作人员",
    "助理政工师": "思想政治工作人员",
    "政工员": "思想政治工作人员"
  },
  "aliasToName": {
    "正高级教师（中学）": "正高级教师",
    "正高级教师（小学）": "正高级教师",
    "正高级教师（幼儿园）": "正高级教师",
    "正高级教师（中）": "正高级教师",
    "正高级教师（小）": "正高级教师",
    "正高级教师（幼）": "正高级教师",
    "中学高级教师": "高级教师",
    "小中高": "高级教师",
    "高级教师（中学）": "高级教师",
    "高级教师（小学）": "高级教师",
    "高级教师（幼儿园）": "高级教师",
    "中小学高级教师": "高级教师",
    "中高": "高级教师",
    "中教高级": "高级教师",
    "高级教师（中）": "高级教师",
    "高级教师（小）": "高级教师",
    "高级教师（幼）": "高级教师",
    "中学一级教师": "一级教师",
    "小学高级教师": "一级教师",
    "幼儿园高级教师": "一级教师",
    "一级教师（中学）": "一级教师",
    "一级教师（小学）": "一级教师",
    "一级教师（幼儿园）": "一级教师",
    "中一": "一级教师",
    "小高": "一级教师",
    "一级教师（中）": "一级教师",
    "一级教师（小）": "一级教师",
    "一级教师（幼）": "一级教师",
    "中学二级教师": "二级教师",
    "小学一级教师": "二级教师",
    "幼儿园一级教师": "二级教师",
    "二级教师（中学）": "二级教师",
    "二级教师（小学）": "二级教师",
    "二级教师（幼儿园）": "二级教师",
    "中二": "二级教师",
    "小一": "二级教师",
    "二级教师（中）": "二级教师",
    "二级教师（小）": "二级教师",
    "二级教师（幼）": "二级教师",
    "中学三级教师": "三级教师",
    "小学二级教师": "三级教师",
    "小学三级教师": "三级教师",
    "幼儿园二级教师": "三级教师",
    "幼儿园三级教师": "三级教师",
    "三级教师（中学）": "三级教师",
    "三级教师（小学）": "三级教师",
    "三级教师（幼儿园）": "三级教师",
    "中三": "三级教师",
    "小二": "三级教师",
    "小三": "三级教师",
    "三级教师（中）": "三级教师",
    "三级教师（小）": "三级教师",
    "三级教师（幼）": "三级教师",
    "高讲": "高级讲师",
    "助讲": "助理讲师",
    "助理讲师": "助教",
    "研究员(Z)": "研究员",
    "副研究员(Z)": "副研究员",
    "助理研究员(Z)": "助理研究员",
    "研究实习员(Z)": "研究实习员",
    "研究员(S)": "研究员",
    "副研究员(S)": "副研究员",
    "助理研究员(S)": "助理研究员",
    "研究实习员(S)": "研究实习员",
    "正高级高级工程师": "正高级工程师",
    "教授级高级工程师": "正高级工程师",
    "教授级高级实验师": "正高级实验师",
    "教授级高级农艺师": "正高级农艺师",
    "教授级高级兽医师": "正高级兽医师",
    "教授级高级畜牧师": "正高级畜牧师",
    "农技推广研究员": "农业技术推广研究员",
    "主治（主管）医师": "主治医师",
    "会计师（中）": "会计师",
    "会计师（初）": "助理会计师",
    "编辑(X)": "编辑",
    "助理编辑(X)": "助理编辑",
    "编辑(C)": "编辑",
    "助理编辑(C)": "助理编辑",
    "研究馆员(T)": "研究馆员",
    "副研究馆员(T)": "副研究馆员",
    "馆员(T)": "馆员",
    "管理员(T)": "管理员",
    "研究馆员(W)": "研究馆员",
    "副研究馆员(W)": "副研究馆员",
    "馆员(W)": "馆员",
    "管理员(W)": "管理员",
    "研究馆员(D)": "研究馆员",
    "副研究馆员(D)": "副研究馆员",
    "馆员(D)": "馆员",
    "管理员(D)": "管理员",
    "高级轮船长": "正高级轮机长",
    "高级电机员": "正高级船舶电子员",
    "一级飞行员": "一级飞行员",
    "一级领航员": "一级领航员",
    "一级飞行通信员": "一级飞行通信员",
    "一级飞行机械员": "一级飞行机械员",
    "高级技师": "技术工一级（高级技师）",
    "技师": "技术工二级（技师）",
    "高级工": "技术工三级（高级工）",
    "中级工": "技术工四级（中级工）",
    "中级技工": "技术工四级（中级工）",
    "初级工": "技术工五级（初级工）",
    "科员": "一级科员",
    "一级职员": "管理岗一级（部级正职）",
    "二级职员": "管理岗二级（部级副职）",
    "三级职员": "管理岗三级（厅级正职）",
    "四级职员": "管理岗四级（厅级副职）",
    "五级职员": "管理岗五级（处级正职）",
    "六级职员": "管理岗六级（处级副职）",
    "七级职员": "管理岗七级（科级正职）",
    "八级职员": "管理岗八级（科级副职）",
    "九级职员": "管理岗九级（科员）",
    "十级职员": "管理岗十级（办事员）",
    "办事员": "管理岗十级（办事员）",
    "管理岗一级": "管理岗一级（部级正职）",
    "管理岗二级": "管理岗二级（部级副职）",
    "管理岗三级": "管理岗三级（厅级正职）",
    "管理岗四级": "管理岗四级（厅级副职）",
    "管理岗五级": "管理岗五级（处级正职）",
    "管理岗六级": "管理岗六级（处级副职）",
    "管理岗七级": "管理岗七级（科级正职）",
    "管理岗八级": "管理岗八级（科级副职）",
    "管理岗九级": "管理岗九级（科员）",
    "管理岗十级": "管理岗十级（办事员）"
  },
  "names": [
    "一等引航员、二等引航员",
    "一级作曲",
    "一级公证员",
    "一级实习指导教师",
    "一级导演",
    "一级律师",
    "一级指挥",
    "一级播音员",
    "一级教师",
    "一级教师（中学）",
    "一级教师（中）",
    "一级教师（小学）",
    "一级教师（小）",
    "一级教师（幼儿园）",
    "一级教师（幼）",
    "一级教练",
    "一级文学创作",
    "一级校对",
    "一级演员",
    "一级演奏员",
    "一级编剧",
    "一级美术师",
    "一级舞美设计师",
    "一级领航员",
    "一级飞行员",
    "一级飞行机械员",
    "一级飞行通信员",
    "三等引航员、助理引航员",
    "三级作曲",
    "三级公证员",
    "三级实习指导教师",
    "三级导演",
    "三级律师",
    "三级指挥",
    "三级播音员",
    "三级教师",
    "三级教师（中学）",
    "三级教师（中）",
    "三级教师（小学）",
    "三级教师（小）",
    "三级教师（幼儿园）",
    "三级教师（幼）",
    "三级教练",
    "三级文学创作",
    "三级校对",
    "三级演员",
    "三级演奏员",
    "三级编剧",
    "三级美术师",
    "三级舞美设计师",
    "三级领航员",
    "三级飞行员",
    "三级飞行机械员",
    "三级飞行通信员",
    "中学一级教师",
    "中学三级教师",
    "中学二级教师",
    "中学高级教师",
    "中小学高级教师",
    "主任医师",
    "主任技师",
    "主任护师",
    "主任播音员",
    "主任编辑",
    "主任舞台技师",
    "主任药师",
    "主任记者",
    "主治医师",
    "主管技师",
    "主管护师",
    "主管药师",
    "二副、三副",
    "二等报务员、限用报务员",
    "二等电机员",
    "二管轮、三管轮",
    "二级作曲",
    "二级公证员",
    "二级实习指导教师",
    "二级导演",
    "二级律师",
    "二级指挥",
    "二级播音员",
    "二级教师",
    "二级教师（中学）",
    "二级教师（中）",
    "二级教师（小学）",
    "二级教师（小）",
    "二级教师（幼儿园）",
    "二级教师（幼）",
    "二级教练",
    "二级文学创作",
    "二级校对",
    "二级演员",
    "二级演奏员",
    "二级编剧",
    "二级美术师",
    "二级舞美设计师",
    "二级领航员",
    "二级飞行员",
    "二级飞行机械员",
    "二级飞行通信员",
    "会计员",
    "会计师",
    "公证员助理",
    "关务员",
    "关务监督",
    "兽医师",
    "兽医技术员",
    "农业技术员",
    "农业技术推广研究员",
    "农艺师",
    "副主任医师",
    "副主任技师",
    "副主任护师",
    "副主任药师",
    "副教授",
    "副研究员",
    "副研究馆员",
    "副编审",
    "副译审",
    "助教",
    "助理会计师",
    "助理关务监督",
    "助理兽医师",
    "助理农艺师",
    "助理实验师",
    "助理审计师",
    "助理工程师",
    "助理工艺美术师",
    "助理技术编辑",
    "助理政工师",
    "助理畜牧师",
    "助理研究员",
    "助理经济师",
    "助理统计师",
    "助理编辑",
    "助理翻译",
    "助理记者",
    "助理讲师",
    "助理馆员",
    "医士",
    "医师",
    "四级作曲",
    "四级公证员",
    "四级导演",
    "四级律师",
    "四级指挥",
    "四级文学创作",
    "四级演员",
    "四级演奏员",
    "四级编剧",
    "四级美术师",
    "四级舞美设计师",
    "四级领航员",
    "四级飞行员",
    "四级飞行机械员",
    "四级飞行通信员",
    "国家级教练",
    "实验员",
    "实验师",
    "审计员",
    "审计师",
    "小学一级教师",
    "小学三级教师",
    "小学二级教师",
    "小学高级教师",
    "工程师",
    "工艺美术员",
    "工艺美术师",
    "幼儿园一级教师",
    "幼儿园三级教师",
    "幼儿园二级教师",
    "幼儿园高级教师",
    "律师助理",
    "技士",
    "技师",
    "技术员",
    "技术编辑",
    "技术设计员",
    "护士",
    "护师",
    "播音指导",
    "政工员",
    "政工师",
    "教授",
    "正高级会计师",
    "正高级兽医师",
    "正高级农艺师",
    "正高级实习指导教师",
    "正高级实验师",
    "正高级审计师",
    "正高级工程师",
    "正高级工艺美术师",
    "正高级引航员",
    "正高级教师",
    "正高级教师（中学）",
    "正高级教师（中）",
    "正高级教师（小学）",
    "正高级教师（小）",
    "正高级教师（幼儿园）",
    "正高级教师（幼）",
    "正高级畜牧师",
    "正高级经济师",
    "正高级统计师",
    "正高级船舶电子员",
    "正高级船长",
    "正高级讲师",
    "正高级轮机长",
    "正高级领航员",
    "正高级飞行员",
    "正高级飞行机械员",
    "正高级飞行通信员",
    "电影放映主任技师",
    "电影放映技师",
    "电影放映技术员",
    "畜牧师",
    "畜牧技术员",
    "研究员",
    "研究实习员",
    "研究馆员",
    "管理员",
    "经济员",
    "经济师",
    "统计员",
    "统计师",
    "编审",
    "编辑",
    "翻译",
    "舞台技师",
    "舞台技术员",
    "船长、大副",
    "药士",
    "药师",
    "记者",
    "讲师",
    "译审",
    "轮机长、大管轮",
    "通用报务员、一等报务员",
    "通用电机员、一等电机员",
    "馆员",
    "高级会计师",
    "高级关务监督",
    "高级兽医师",
    "高级农艺师",
    "高级实习指导教师",
    "高级实验师",
    "高级审计师",
    "高级工程师",
    "高级工艺美术师",
    "高级引航员",
    "高级报务员",
    "高级政工师",
    "高级教师",
    "高级教师（中学）",
    "高级教师（中）",
    "高级教师（小学）",
    "高级教师（小）",
    "高级教师（幼儿园）",
    "高级教师（幼）",
    "高级教练",
    "高级畜牧师",
    "高级经济师",
    "高级统计师",
    "高级编辑",
    "高级舞台技师",
    "高级船舶电子员",
    "高级船长",
    "高级记者",
    "高级讲师",
    "高级轮机长",
    "管理岗一级（部级正职）",
    "管理岗二级（部级副职）",
    "管理岗三级（厅级正职）",
    "管理岗四级（厅级副职）",
    "管理岗五级（处级正职）",
    "管理岗六级（处级副职）",
    "管理岗七级（科级正职）",
    "管理岗八级（科级副职）",
    "管理岗九级（科员）",
    "管理岗十级（办事员）",
    "技术工一级（高级技师）",
    "技术工二级（技师）",
    "技术工三级（高级工）",
    "技术工四级（中级工）",
    "技术工五级（初级工）",
    "普通工",
    "一级巡视员",
    "二级巡视员",
    "一级调研员",
    "二级调研员",
    "三级调研员",
    "四级调研员",
    "一级主任科员",
    "二级主任科员",
    "三级主任科员",
    "四级主任科员",
    "一级科员",
    "二级科员",
    "督办",
    "一级高级主办",
    "二级高级主办",
    "三级高级主办",
    "四级高级主办",
    "一级主办",
    "二级主办",
    "三级主办",
    "四级主办",
    "一级行政执法员",
    "二级行政执法员",
    "一级总监",
    "二级总监",
    "一级高级主管",
    "二级高级主管",
    "三级高级主管",
    "四级高级主管",
    "一级主管",
    "二级主管",
    "三级主管",
    "四级主管",
    "专业技术员"
  ]
};

